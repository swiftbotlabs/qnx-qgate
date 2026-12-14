"""`qgate explain`: ask a language model why a gated build failed and how to fix it, then prove the fix by re-trace.

The gate's verdict never depends on the model. qgate first finds the failure from the kernel trace (a causal fact);
`explain` then hands the model what a reviewer would read: the failing checks and their blocking chains, the kernel
events of the worst window (thread names, priorities, states, kernel calls, in order) and the source files you pass.
The model answers with the cause, a concrete code change and the checks that change should turn green. You apply
the change, rebuild, re-trace and run `qgate check` again: only that second verdict counts.

Any OpenAI-compatible chat endpoint works: QGATE_LLM_URL (default: Google's Gemini endpoint), QGATE_LLM_MODEL,
QGATE_LLM_KEY. `--prompt-only` prints the prompt and sends nothing. Time values are left out of the prompt.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request

from .trace import Trace

DEFAULT_URL = "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions"
DEFAULT_MODEL = "gemini-3.5-flash"
MAX_SOURCE_CHARS = 16000
MAX_EVENTS = 80

SYSTEM = (
    "You review failed builds of real-time software on the QNX 8.0 microkernel. A trace-based gate has already proven "
    "the failure from the kernel's own event trace; your job is to explain it to the developer and propose the smallest "
    "correct code change. QNX facts: mutexes use priority inheritance unless the protocol is changed; MsgSend blocks "
    "the client SEND- then REPLY-blocked until the server replies; a server thread runs at the priority of the message "
    "it received (client priority inheritance) only for the message it is handling; message queues have no priority "
    "inheritance; MsgSendPulse does not block. Answer ONLY with a JSON object with keys: cause (2-4 sentences naming "
    "the threads and the mechanism), fix_file, fix (a unified diff against the given source, or exact lines to change), "
    "expect_pass (list of the failing check names this change should turn to PASS), confidence (low|medium|high)."
)


def _window_events(tr: Trace, window: tuple[float, float], labels: dict) -> list[str]:
    a, b = window
    a = max(0.0, a - max(b - a, 2000.0))   # include the lead-up: the cause usually starts before the late event
    lo = tr.t0 + int(a * tr.cycles_per_sec / 1e6)
    hi = tr.t0 + int(b * tr.cycles_per_sec / 1e6)
    out = []
    keep = set(labels)                      # thread roles from the config: the threads the checks are about
    running = None                          # thread on the CPU, to say who made each kernel call
    noise = ("tracelogger", "procnto", "devb-", "slogger", "pipe", "devc-")
    for e in tr.events:
        if e.cycles > hi or len(out) >= MAX_EVENTS:
            break
        if e.cls == "THREAD" and e.name.startswith("TH") and e.pid_tid():
            pt = e.pid_tid()
            if e.name == "THRUNNING":
                running = pt
            if e.cycles < lo:
                continue
            pname = tr.proc_names.get(pt[0], "")
            if keep and pt not in keep and any(pname.split("/")[-1].startswith(n) for n in noise):
                continue
            who = labels.get(pt) or f"{pname.split('/')[-1] or 'pid ' + str(pt[0])}/t{pt[1]}"
            out.append(f"{e.name[2:]:10s} {who} prio {e.params.get('priority', '?')}")
        elif e.cycles >= lo and e.cls in ("KER_CALL", "COMM") and running and (not keep or running in keep) \
                and e.name.split("/")[0] in (
                "SYNC_MUTEX_LOCK", "SYNC_MUTEX_UNLOCK", "MSG_SENDV", "MSG_SENDVNC", "MSG_RECEIVEV", "MSG_REPLYV",
                "MSG_QUEUE_SEND", "MSG_QUEUE_RECEIVE", "MSG_SEND_PULSE", "SYNC_CONDVAR_WAIT", "SYNC_CONDVAR_SIGNAL"):
            out.append(f"  {labels.get(running, 't' + str(running[1]))} calls {e.name.split('/')[0]}")
    return out


def strip_comments(src: str) -> str:
    """Drop C comments (keeps string literals), so a comment that names the bug cannot hand the model the answer."""
    out, i, n = [], 0, len(src)
    while i < n:
        c = src[i]
        if c in "\"'":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            out.append(src[i:j + 1]); i = j + 1
        elif src.startswith("/*", i):
            j = src.find("*/", i + 2); i = n if j < 0 else j + 2
        elif src.startswith("//", i):
            j = src.find("\n", i); i = n if j < 0 else j
        else:
            out.append(c); i += 1
    return re.sub(r"\n\s*\n(\s*\n)+", "\n\n", "".join(out))


def build_prompt(tr: Trace, checks, spans: dict, labels: dict, sources: list[str], redact,
                 context: list[str] = (), no_comments: bool = False) -> str:
    failing = [c for c in checks if c.status in ("fail", "error")]
    parts = ["Failing checks (from the gate; time values removed):"]
    for c in failing:
        parts.append(f"- {c.name} [{c.kind}]: {redact(c.message)}")
    for c in failing:
        if spans.get(c.name):
            w = max(spans[c.name], key=lambda s: s[1] - s[0])
            pids = {k[0] for k in labels} | {int(x) for f in failing for x in re.findall(r"\[(\d+)\]", f.message)}
            graph = wait_for_graph(tr, (w[0] + w[1]) / 2, labels, pids or None)
            if graph:
                parts.append(f"\nWait-for graph in the middle of the worst window of '{c.name}' (who waits for whom):")
                parts += [f"  {x}" for x in graph]
            ev = _window_events(tr, w, labels)
            if ev:
                parts.append(f"\nKernel events in the worst window of '{c.name}', in order:")
                parts += [f"  {x}" for x in ev]
            break
    if labels:
        parts.append("\nThread roles from the gate config: " + ", ".join(f"{v} = pid {k[0]} tid {k[1]}"
                                                                         for k, v in labels.items()))
    for line in context:
        parts.append(f"\nHow the system was run: {line}")
    for path in sources:
        with open(path, encoding="utf-8", errors="replace") as fh:
            src = fh.read()
        if no_comments:
            src = strip_comments(src)
        if len(src) > MAX_SOURCE_CHARS:
            src = src[:MAX_SOURCE_CHARS] + "\n/* ... truncated ... */"
        parts.append(f"\nSource file {os.path.basename(path)}:\n```c\n{src}\n```")
    return "\n".join(parts)


def ask(prompt: str, timeout: float = 300.0) -> dict:
    return _chat([{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}], timeout)


def _chat(messages: list[dict], timeout: float = 300.0) -> dict:
    key = os.environ.get("QGATE_LLM_KEY")
    if not key:
        raise ValueError("set QGATE_LLM_KEY (and optionally QGATE_LLM_URL, QGATE_LLM_MODEL), or use --prompt-only")
    body = {"model": os.environ.get("QGATE_LLM_MODEL", DEFAULT_MODEL), "temperature": 0,
            "messages": messages}
    req = urllib.request.Request(os.environ.get("QGATE_LLM_URL", DEFAULT_URL), data=json.dumps(body).encode(),
                                 headers={"Content-Type": "application/json", "Authorization": f"Bearer {key}"})
    for attempt in range(5):                # free API tiers answer 429/503 when busy: back off and retry
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.load(r)
            break
        except urllib.error.HTTPError as ex:
            if ex.code not in (429, 500, 503) or attempt == 4:
                raise
            time.sleep(10 * (attempt + 1))
            continue
        except TimeoutError:
            if attempt == 4:
                raise
            time.sleep(10 * (attempt + 1))
    text = data["choices"][0]["message"]["content"]
    m = re.search(r"\{.*\}", text, re.S)
    if not m:
        raise ValueError("the model did not answer with JSON")
    ans = json.loads(m.group(0), strict=False)  # models put raw newlines inside strings (diffs)
    ans["model"] = body["model"]
    return ans


# --- wait-for graph and patch mode -----------------------------------------------------------------------------------

_SYSTEM_PROCS = ("procnto", "tracelogger", "slogger", "pci-server", "devc-", "devb-", "fsevmgr", "ksh", "random",
                 "pipe", "dumper", "qconn", "sshd", "dhcpcd", "io-usb", "io-sock", "ping", "sleep", "mqueue", "waitfor")


def wait_for_graph(tr: Trace, at_us: float, labels: dict, pids: set[int] | None = None) -> list[str]:
    """Who waits for whom at one moment of the trace, in words: each blocked thread of the program, the object it
    waits on and that object's owner, plus what is running and ready. Mutexes are named M1, M2, ... in the order
    they are first contended in the trace (the kernel only sees a mutex when a thread has to wait for it; the owner
    comes from the owner word the kernel logs with SyncMutexLock, low 16 bits = the owner's tid). No time values."""
    at = tr.t0 + int(at_us * tr.cycles_per_sec / 1e6)
    running: dict[int, tuple[int, int]] = {}
    state: dict[tuple[int, int], str] = {}
    prio: dict[tuple[int, int], int] = {}
    mutex_wait: dict[tuple[int, int], tuple[str, int | None]] = {}   # thread -> (mutex id, owner tid or None)
    send_to: dict[tuple[int, int], int] = {}                          # thread -> server pid of its last MsgSend
    mids: dict[str, str] = {}
    waits: dict[str, int] = {}
    dup = {}
    for pid, name in tr.proc_names.items():
        dup.setdefault(name.split("/")[-1], []).append(pid)

    def pname(pid):
        name = tr.proc_names.get(pid, "").split("/")[-1] or f"pid {pid}"
        return f"{name}[{pid}]" if len(dup.get(name, ())) > 1 else name

    def keep(pt):
        if pt in labels:
            return True
        if pids:
            return pt[0] in pids
        name = tr.proc_names.get(pt[0], "").split("/")[-1]
        return bool(name) and not name.startswith(_SYSTEM_PROCS)

    def who(pt):
        if pt in labels:
            return f"{labels[pt]} (prio {prio.get(pt, '?')})"
        return f"{pname(pt[0])}/t{pt[1]} (prio {prio.get(pt, '?')})"

    for e in tr.events:
        if e.cycles > at:
            break
        if e.cls == "THREAD" and e.name.startswith("TH"):
            pt = e.pid_tid()
            if not pt:
                continue
            st = e.name[2:]
            state[pt] = st
            try:
                prio[pt] = int(e.params.get("priority", prio.get(pt, -1)))
            except ValueError:
                pass
            if st == "RUNNING":
                running[e.cpu] = pt
            if st == "RUNNING":
                mutex_wait.pop(pt, None)
        elif e.cls == "COMM" and e.name == "SND_MESSAGE" and running.get(e.cpu):
            try:                                              # the sender is on the CPU; pid names the server
                send_to[running[e.cpu]] = int(e.params.get("pid", "-1").split("(")[0], 0)
            except ValueError:
                pass
        elif e.cls == "KER_CALL":
            pt = running.get(e.cpu)
            if not pt:
                continue
            nm = e.name.split("/")[0]
            if nm == "SYNC_MUTEX_LOCK" and "sync_p" in e.params and keep(pt):
                addr = (pt[0], e.params["sync_p"])
                mid = mids.setdefault(addr, f"M{len(mids) + 1}")
                waits[mid] = waits.get(mid, 0) + 1
                owner = None
                try:
                    w = int(e.params.get("owner", "-1"), 0) & 0xFFFFFFFF
                    if w != 0xFFFFFFFF and w & 0xFFFF:
                        owner = w & 0xFFFF
                except ValueError:
                    pass
                mutex_wait[pt] = (mid, owner)

    out = []
    for pt in sorted(state):
        if not keep(pt):
            continue
        st = state[pt]
        if st == "MUTEX" and pt in mutex_wait:
            mid, owner = mutex_wait[pt]
            if owner is not None:
                opt = (pt[0], owner)
                out.append(f"{who(pt)} waits for mutex {mid}, held by {who(opt)} which is {state.get(opt, '?')}")
            else:
                out.append(f"{who(pt)} waits for mutex {mid} (owner not logged)")
        elif st in ("REPLY", "SEND") and pt in send_to:
            srv = send_to[pt]
            out.append(f"{who(pt)} is {st}-blocked on a message to {pname(srv)}")
        elif st not in ("RUNNING", "READY", "DEAD"):
            out.append(f"{who(pt)} is {st}")
    run_now = [who(p) for p in running.values() if keep(p) and state.get(p) == "RUNNING"]
    ready = [who(p) for p, s in sorted(state.items()) if s == "READY" and keep(p)]
    if run_now:
        out.append("running: " + ", ".join(run_now))
    if ready:
        out.append("ready, not running: " + ", ".join(ready))
    if mids:
        out.append("contended mutexes in this trace: " + ", ".join(f"{m} ({waits[m]} waits)" for m in mids.values()))
    return out


PATCH_SYSTEM = SYSTEM.split("Answer ONLY")[0] + (
    "Answer ONLY with a JSON object with keys: cause (2-4 sentences naming the threads and the mechanism), "
    "edits (a list of {\"file\": name, \"find\": exact text copied from the source, \"replace\": new text}; each "
    "find must occur exactly once in that file; keep edits minimal; [] if the fix is only in how the program is "
    "run), run (the full new command line if the fix changes how the program is run, else null; same program), "
    "keeps (one sentence: why the program still does all of its work after the change), expect_pass (list of the "
    "failing check names this change should turn to PASS), confidence (low|medium|high). Do not remove the work a "
    "thread does to make a check pass: the fix must keep the program's behaviour.")


def apply_edits(sources: dict[str, str], edits: list[dict]) -> dict[str, str]:
    """Apply the model's find/replace edits. Fails closed: an unknown file or a `find` that does not occur exactly
    once raises ValueError (nothing is half-applied)."""
    out = dict(sources)
    if not isinstance(edits, list):
        raise ValueError("edits must be a list")
    for i, ed in enumerate(edits, 1):
        f, find, rep = ed.get("file"), ed.get("find"), ed.get("replace")
        if f not in out:
            if len(out) == 1 and f is None:
                f = next(iter(out))
            else:
                raise ValueError(f"edit {i}: unknown file {f!r}")
        if not isinstance(find, str) or not find or not isinstance(rep, str):
            raise ValueError(f"edit {i}: needs non-empty find and a replace string")
        n = out[f].count(find)
        if n != 1:
            raise ValueError(f"edit {i}: find text occurs {n} times in {f} (must be exactly once)")
        out[f] = out[f].replace(find, rep, 1)
    return out


def ask_patch(prompt: str, history: list[dict] | None = None, timeout: float = 300.0) -> tuple[dict, list[dict]]:
    """Like ask(), in patch mode, keeping the conversation so a failed attempt can be fed back."""
    msgs = list(history or [{"role": "system", "content": PATCH_SYSTEM}])
    msgs.append({"role": "user", "content": prompt})
    ans = _chat(msgs, timeout)
    msgs.append({"role": "assistant", "content": json.dumps({k: v for k, v in ans.items() if k != "model"})})
    return ans, msgs

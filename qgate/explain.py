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
    key = os.environ.get("QGATE_LLM_KEY")
    if not key:
        raise ValueError("set QGATE_LLM_KEY (and optionally QGATE_LLM_URL, QGATE_LLM_MODEL), or use --prompt-only")
    body = {"model": os.environ.get("QGATE_LLM_MODEL", DEFAULT_MODEL), "temperature": 0,
            "messages": [{"role": "system", "content": SYSTEM}, {"role": "user", "content": prompt}]}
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

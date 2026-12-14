#!/usr/bin/env python3
"""Closed loop: a model proposes a patch, qgate proves or rejects it on QNX 8.0. No person in between.

For each planted fault whose source we have:
  1. make the broken-only program: the demo source with the fixed variant taken out (a fixed list of exact edits,
     each must hit exactly once), so the model cannot just switch a flag the demo already has;
  2. control: build it with qcc, run it on QNX 8.0 under the instrumented kernel, gate the trace: it must FAIL,
     or the case is void;
  3. give the model what a CI reviewer would see: the failing checks, the wait-for graph and kernel events of the
     worst window, the thread roles, the command line and the source with comments stripped. It answers with exact
     find/replace edits (and/or a new command line);
  4. apply the edits (fail closed), rebuild, run the program RUNS times in one QEMU boot, gate every trace and check
     the program's own output (it exits 0 and still does its work: the counters below are > 0);
  5. green = every run passes the gate and the output check. Otherwise the model gets the result back (compiler
     errors, or the checks that still fail plus the new wait-for graph) and tries again, up to ATTEMPTS times.

Every attempt is saved whole (prompt, answer, patched source, verdicts) in bench/fixloop/. Nothing from the SDP is
written there; traces stay in --work. Time values are left out of prompts and results (QNX licence 4.6(i)).

Usage:  QGATE_LLM_KEY=... python3 scripts/fix_loop.py --work DIR [--only NAME] [--attempts 3] [--runs 3]
Needs:  the QNX SDP 8.0 environment (qnxsdp-env.sh: qcc, mkqnximage, traceprinter) and qemu-system-x86_64.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import shlex
import subprocess
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from qgate import explain, gate  # noqa: E402
from qgate.cli import redact_times  # noqa: E402
from qgate.trace import parse_file  # noqa: E402

B = "examples/rtdemo-baseline.json"
# The broken-only programs: every fixed variant, the flags that select it and the strings that name it are taken out,
# so the source the model reads is a program with a bug, not a program with a switch.
RT_NOPI = [("no_pi ? PTHREAD_PRIO_NONE : PTHREAD_PRIO_INHERIT", "PTHREAD_PRIO_NONE"),
           ('        if (!strcmp(argv[i], "--no-pi")) no_pi = 1;\n        else if (!strcmp(argv[i], "--via-server"))',
            '        if (!strcmp(argv[i], "--via-server"))'),
           ('"usage: %s [--no-pi] [--via-server]', '"usage: %s [--via-server]'),
           ("int no_pi = 0, seconds = 3;", "int seconds = 3;"),
           ('no_pi ? "PRIO_NONE" : "PRIO_INHERIT"', '"PRIO_NONE"')]
QF_BROKEN = [("            if (fixed) MsgSendPulse(first, 20, PULSE_AUDIT, m.r.hops);\n            else MsgSend(",
              "            MsgSend("),
             ("int trip_ms, int fixed, int in_fd", "int trip_ms, int in_fd"),
             ('    int fixed = has_flag(argc, argv, "--fixed");\n', ""),
             ("node_main(i, nodes, trip, fixed, down", "node_main(i, nodes, trip, down"),
             ('nodes, trip, fixed ? "fixed" : "broken", alive', 'nodes, trip, "-", alive'),
             ("static int lo_trip_ms = 100, lo_fixed = 0;", "static int lo_trip_ms = 100;"),
             ('    lo_fixed = has_flag(argc, argv, "--fixed");\n', ""),
             ("if (!lo_fixed && tick >= lo_trip_ms)", "if (tick >= lo_trip_ms)"),
             ('lo_trip_ms, lo_fixed ? "fixed" : "broken", writer_rounds', 'lo_trip_ms, "-", writer_rounds'),
             ('mq_sensor_prio = has_flag(argc, argv, "--fixed") ? 60 : 10;', "mq_sensor_prio = 10;"),
             ('mq_sensor_prio == 60 ? "fixed" : "broken", mq_sensor_prio', '"-", mq_sensor_prio')]
CASES = [
    ("rtdemo-nopi", "demo/rtdemo.c", RT_NOPI, "tests/real/tcg/nopi.txt.gz", "examples/rtdemo.toml", B,
     "rtdemo --seconds 1 --msg-work-us 20", ["cycles"],
     "PTHREAD_PRIO_INHERIT (or a priority ceiling) on the shared mutex"),
    ("rtdemo-via-server-nopi", "demo/rtdemo.c", RT_NOPI, "tests/real/tcg/via-server-nopi.txt.gz",
     "examples/rtdemo.toml", B, "rtdemo --seconds 1 --msg-work-us 20 --via-server", ["cycles"],
     "PTHREAD_PRIO_INHERIT (or a priority ceiling) on the mutex the store server takes"),
    ("deadlock", "demo/qfaults.c", QF_BROKEN,
     "tests/real/faults/deadlock-broken-09.txt.gz", "examples/deadlock.toml", None,
     "qfaults deadlock --nodes 6 --trip-ms 50 --seconds 1", [],
     "the last node reports back with MsgSendPulse() instead of MsgSend()"),
    ("lockorder", "demo/qfaults.c", QF_BROKEN,
     "tests/real/faults/lockorder-broken-01.txt.gz", "examples/lockorder.toml", None,
     "qfaults lockorder --trip-ms 90 --seconds 1", ["writer_rounds", "flusher_rounds"],
     "the flusher takes the two mutexes in the writer's order"),
    ("mqueue", "demo/qfaults.c", QF_BROKEN,
     "tests/real/faults/mqueue-broken-02.txt.gz", "examples/mqueue.toml", None,
     "@trace=4 qfaults mqueue --seconds 2", ["sent", "received"],
     "the queue writer runs at the reader's priority"),
    ("irq", "demo/qfaults.c", QF_BROKEN, "tests/real/faults/irq-broken-04.txt.gz", "examples/irq.toml", None,
     "qfaults irq --handler-prio 10 --hog-prio 30 --hog-burst-us 3000 --hog-period-us 5000 --seconds 1",
     ["interrupts_handled"], "the interrupt handler thread runs above the load"),
    ("pulse", "demo/qfaults.c", QF_BROKEN, "tests/real/faults/pulse-broken-06.txt.gz", "examples/pulse.toml", None,
     "qfaults pulse --period-us 1000 --work-us 1200 --seconds 1", ["sent", "handled"],
     "the consumer needs less time per pulse than the pulse period"),
    # Held out: demo/svcmix.c was written after the 7 cases above had been run; its programs have no committed capture
    # (the model sees the control run's trace) and no fixed variant anywhere in the repository's C sources.
    ("svcmix-cache", "demo/svcmix.c", [], None, "examples/lockorder.toml", None, "svcmix cache --seconds 1",
     ["lookups", "fetches", "served"], "the lookup thread releases the cache lock before it sends to the store server"),
    ("svcmix-pingpong", "demo/svcmix.c", [], None, "examples/lockorder.toml", None, "svcmix pingpong --seconds 1",
     ["syncs", "acks"], "server B replies before it sends its acknowledgement (or acknowledges with a pulse)"),
    ("svcmix-workers", "demo/svcmix.c", [], None, "examples/lockorder.toml", None, "svcmix workers --seconds 1",
     ["done0", "done1", "done2"], "every worker takes the two table locks in one global order"),
]
HELD_OUT = ("svcmix-cache", "svcmix-pingpong", "svcmix-workers")
OUT = "bench/fixloop"
WORD = re.compile(r"[A-Za-z0-9_.,=/+-]{1,64}")


def broken_only(src_path: str, edits) -> str:
    """The program the model sees and patches: the fixed variant taken out, every comment stripped (the demo's
    comments name the planted bugs), so the model's find/replace text is matched against exactly what it read."""
    with open(os.path.join(ROOT, src_path)) as fh:
        src = fh.read()
    for find, rep in edits:
        n = src.count(find)
        if n != 1:
            raise SystemExit(f"broken-only edit for {src_path}: {find!r} occurs {n} times (must be 1)")
        src = src.replace(find, rep, 1)
    return explain.strip_comments(src)


# Positive control for the green side: the known fix, written as the model would write it, must turn green with the
# same command lines and checks (python3 scripts/fix_loop.py --reference). If it did not, a correct model patch
# could never be scored green.
REFERENCE = {
    "rtdemo-nopi": ([("pthread_mutexattr_setprotocol(&ma, PTHREAD_PRIO_NONE);",
                      "pthread_mutexattr_setprotocol(&ma, PTHREAD_PRIO_INHERIT);")], None),
    "rtdemo-via-server-nopi": ([("pthread_mutexattr_setprotocol(&ma, PTHREAD_PRIO_NONE);",
                                 "pthread_mutexattr_setprotocol(&ma, PTHREAD_PRIO_INHERIT);")], None),
    "deadlock": ([("MsgSend(first, &m.r, sizeof m.r, NULL, 0);", "MsgSendPulse(first, 20, PULSE_AUDIT, m.r.hops);")],
                 None),
    "lockorder": ([("if (tick >= lo_trip_ms) { first = &m_log; second = &m_cfg; }", "")], None),
    "mqueue": ([("\n    mq_sensor_prio = 10;", "\n    mq_sensor_prio = 60;")], None),
    "irq": ([], "qfaults irq --handler-prio 40 --hog-prio 30 --hog-burst-us 3000 --hog-period-us 5000 --seconds 1"),
    "pulse": ([], "qfaults pulse --period-us 1000 --work-us 600 --seconds 1"),
    "svcmix-cache": ([("            if (MsgSend(coid, &f, sizeof f, &value, sizeof value) == 0) cache[slot] = value + 1;",
                       "            pthread_mutex_unlock(&cache_lock);\n"
                       "            int ok = MsgSend(coid, &f, sizeof f, &value, sizeof value) == 0;\n"
                       "            pthread_mutex_lock(&cache_lock);\n"
                       "            if (ok) cache[slot] = value + 1;")], None),
    "svcmix-pingpong": ([("        MsgSend(to_a, &ack, sizeof ack, NULL, 0);\n        MsgReply(rcvid, EOK, NULL, 0);",
                          "        MsgReply(rcvid, EOK, NULL, 0);\n        MsgSend(to_a, &ack, sizeof ack, NULL, 0);")], None),
    "svcmix-workers": ([("        pthread_mutex_lock(&table[j->src]);\n        long v = cells[j->src];\n        sleep_ms(1);\n"
                         "        pthread_mutex_lock(&table[j->dst]);",
                         "        int lo = j->src < j->dst ? j->src : j->dst, hi = j->src < j->dst ? j->dst : j->src;\n"
                         "        pthread_mutex_lock(&table[lo]);\n        long v = cells[j->src];\n        sleep_ms(1);\n"
                         "        pthread_mutex_lock(&table[hi]);")], None),
}


def check_run(new: str | None, old: str) -> str:
    """The model may change how the program is run, not what is run: same program and subcommand, safe words."""
    if not new:
        return old
    words, ow = shlex.split(new), old.split()
    trace = [w for w in ow if w.startswith("@trace=")]
    ow = [w for w in ow if not w.startswith("@trace=")]
    words = [w for w in words if not w.startswith("@trace=")]
    if words and "/" in words[0]:
        words[0] = os.path.basename(words[0])
    n = 2 if ow[0] in ("qfaults", "svcmix") else 1
    if words[:n] != ow[:n]:
        raise ValueError(f"the new command line must start with {' '.join(ow[:n])!r}")
    for w in words:
        if not WORD.fullmatch(w):
            raise ValueError(f"unsafe word in the command line: {w!r}")
    if "--seconds" in ow and "--seconds" not in words:
        words += ow[ow.index("--seconds"):ow.index("--seconds") + 2]
    return " ".join(trace + words)


def output_ok(text: str, counters: list[str]) -> tuple[bool, str]:
    m = re.search(r"\[exit (-?\d+)\]", text)
    if not m or m.group(1) != "0":
        return False, f"program exit status {m.group(1) if m else 'missing'}"
    for c in counters:
        v = re.search(rf"\b{re.escape(c)}=(\d+)", text)
        if not v or int(v.group(1)) == 0:
            return False, f"program output: {c} is {v.group(1) if v else 'missing'} (the work must still be done)"
    return True, "exit 0" + "".join(f", {c} > 0" for c in counters)


def redact_program_line(line: str) -> str:
    """The programs' own measured timing values (deadline misses, worst gap) are not published (QNX licence 4.6(i))."""
    return re.sub(r"(deadline_misses\(>\d+us\)|worst_gap_us)=\d+", r"\1=…", line)


def gate_trace(txt: str, cfg: str, base: str | None, alias: tuple[str, str] | None = None):
    tr = parse_file(txt)
    if alias:   # each build runs as /data/opt/<case>-a<N>; the config selects threads by the program's real name
        for pid, path in list(tr.proc_names.items()):
            if path.split("/")[-1] == alias[0]:
                tr.proc_names[pid] = alias[1]
    c = gate.load_config(os.path.join(ROOT, cfg))
    b = json.load(open(os.path.join(ROOT, base))) if base else None
    checks, spans = gate.run_checks(tr, c, b, "qemu")
    return tr, c, checks, spans


def build(src: str, name: str, bindir: str) -> tuple[bool, str]:
    path = os.path.join(bindir, f"{name}.c")
    with open(path, "w") as fh:
        fh.write(src)
    r = subprocess.run(["qcc", "-Vgcc_ntox86_64", "-O2", "-Wall", "-o", os.path.join(bindir, name), path],
                       capture_output=True, text=True)
    return r.returncode == 0, (r.stdout + r.stderr)[-3000:]


def session(work: str, tag: str, runs: list[tuple[str, str, str]]) -> str:
    """runs: (scenario name, program file in bin/, args). One QEMU boot for all of them."""
    scen = os.path.join(work, f"{tag}.txt")
    with open(scen, "w") as fh:
        for name, prog, args in runs:
            words = args.split()
            tr = [w for w in words if w.startswith("@trace=")]
            rest = [w for w in words if not w.startswith("@trace=")]
            fh.write(f"{name} | {' '.join(tr + [prog] + rest[1:])}\n")
    out = os.path.join(work, tag)
    r = subprocess.run([sys.executable, "-u", os.path.join(ROOT, "scripts/retrace.py"), scen, "--bin",
                        os.path.join(work, "bin"), "--out", out], capture_output=True, text=True)
    with open(os.path.join(work, f"{tag}.log"), "w") as fh:
        fh.write(r.stdout + r.stderr)
    if r.returncode != 0:
        raise SystemExit(f"retrace session {tag} failed (rc {r.returncode}); see {work}/{tag}.log")
    return out


def verdict(outdir: str, scen: str, cfg: str, base: str | None, counters: list[str], alias=None):
    txt = os.path.join(outdir, f"{scen}.txt")
    o = os.path.join(outdir, f"{scen}.out")
    out_text = open(o).read() if os.path.exists(o) else ""
    if not os.path.exists(txt):
        return {"run": scen, "gate": "error", "failing": ["no trace"], "output_ok": False, "output": "no trace"}, None
    tr, c, checks, spans = gate_trace(txt, cfg, base, alias)
    failing = [ch for ch in checks if ch.status in ("fail", "error")]
    ok, why = output_ok(out_text, counters)
    res = {"run": scen, "gate": "fail" if failing else "pass",
           "failing": [f"{ch.name}: {redact_times(ch.message)}" for ch in failing], "output_ok": ok, "output": why,
           "program_line": redact_program_line(
               next((ln for ln in out_text.splitlines() if ln.startswith(("qfaults:", "rtdemo:", "svcmix:"))), ""))}
    graph = []
    if failing:
        labels = {}
        for sel in gate._threads(c).values():
            pt = sel.resolve(tr)
            if pt:
                labels[pt] = sel.label
        f = failing[0]
        if spans.get(f.name):
            w = max(spans[f.name], key=lambda s: s[1] - s[0])
            pids = {k[0] for k in labels} | {int(x) for x in re.findall(r"\[(\d+)\]", f.message)}
            graph = explain.wait_for_graph(tr, (w[0] + w[1]) / 2, labels, pids or None)
    return res, graph


def first_prompt(case) -> str:
    name, src_path, edits, cap, cfg, base, cmd, counters, known = case
    if cap:
        tr, c, checks, spans = gate_trace(os.path.join(ROOT, cap), cfg, base)
    else:   # held-out case: the model sees the trace of the failing control run, as CI would have it
        prog = cmd.replace("@trace=4 ", "").split()[0]
        tr, c, checks, spans = gate_trace(os.path.join(WORKDIR, "control", f"{name}-control.txt"), cfg, base,
                                          (f"{name}-broken", prog))
    labels = {}
    for sel in gate._threads(c).values():
        pt = sel.resolve(tr)
        if pt:
            labels[pt] = sel.label
    srcfile = os.path.join(WORKDIR, "src", f"{name}-{os.path.basename(src_path)}")
    with open(srcfile, "w") as fh:
        fh.write(broken_only(src_path, edits))
    prompt = explain.build_prompt(tr, checks, spans, labels, [srcfile], redact_times,
                                  [cmd.replace("@trace=4 ", "")])
    return prompt.replace(os.path.basename(srcfile), os.path.basename(src_path))


WORKDIR = ""


def main(argv):
    global WORKDIR
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--work", required=True, help="scratch dir for sources, binaries and traces (not committed)")
    ap.add_argument("--only", action="append")
    ap.add_argument("--attempts", type=int, default=3)
    ap.add_argument("--runs", type=int, default=3)
    ap.add_argument("--reference", action="store_true", help="run the known fixes instead of asking a model")
    a = ap.parse_args(argv)
    WORKDIR = os.path.abspath(a.work)
    for d in ("bin", "src"):
        os.makedirs(os.path.join(WORKDIR, d), exist_ok=True)
    os.makedirs(os.path.join(ROOT, OUT), exist_ok=True)
    cases = [c for c in CASES if not a.only or c[0] in a.only]

    # control: every broken-only program must fail the gate, or its case is void
    runs = []
    for case in cases:
        name, src_path, edits = case[0], case[1], case[2]
        ok, log = build(broken_only(src_path, edits), f"{name}-broken", os.path.join(WORKDIR, "bin"))
        if not ok:
            raise SystemExit(f"{name}: broken-only build failed:\n{log}")
        runs.append((f"{name}-control", f"{name}-broken", case[6]))
    outdir = session(WORKDIR, "control", runs)
    state = {}
    for case in cases:
        res, _ = verdict(outdir, f"{case[0]}-control", case[4], case[5], case[7],
                         (f"{case[0]}-broken", case[6].replace("@trace=4 ", "").split()[0]))
        state[case[0]] = {"case": case[0], "known_fix": case[8], "control": res, "attempts": [], "green": False}
        print(f"control {case[0]}: gate {res['gate']} ({res['output']})", flush=True)
    live = [c for c in cases if state[c[0]]["control"]["gate"] == "fail"]
    for c in cases:
        if c not in live:
            state[c[0]]["void"] = "the broken-only program passed the gate in the control run"

    convo, prompts, cur_src = {}, {}, {}
    cmds = {c[0]: c[6] for c in live}
    for c in live:
        prompts[c[0]] = first_prompt(c)
        cur_src[c[0]] = broken_only(c[1], c[2])
    for attempt in range(1, a.attempts + 1):
        runs, pending = [], {}
        for c in live:
            name, src_path, cmd = c[0], c[1], cmds[c[0]]
            st = state[name]
            if st["green"] or st.get("no_answer"):
                continue
            rec = {"attempt": attempt, "prompt": prompts[name]}
            st["attempts"].append(rec)
            try:
                if a.reference:
                    ed, rn = REFERENCE[name]
                    ans = {"edits": [{"file": os.path.basename(src_path), "find": f, "replace": r} for f, r in ed],
                           "run": rn, "model": "reference (the known fix)"}
                else:
                    ans = None
                    for wait in (0, 90, 300):          # a busy or rate-limited API is not the model's attempt
                        time.sleep(wait)
                        try:
                            ans, convo[name] = explain.ask_patch(prompts[name], convo.get(name))
                            break
                        except (OSError, ValueError, KeyError) as ex:
                            rec.setdefault("api_errors", []).append(str(ex))
                    if ans is None:
                        raise RuntimeError("; ".join(rec["api_errors"]))
            except Exception as ex:  # noqa: BLE001
                rec["error"] = f"no answer from the model API: {ex}"
                st["no_answer"] = True                 # left out of the success rate, reported on its own
                continue
            rec["answer"] = ans
            fname = os.path.basename(src_path)
            try:
                patched = explain.apply_edits({fname: cur_src[name]}, ans.get("edits") or [])[fname]
                run = check_run(ans.get("run"), cmd)
            except ValueError as ex:
                rec["result"] = f"not applied: {ex}"
                prompts[name] = (f"Your answer could not be applied: {ex}. The source is unchanged. "
                                 "Answer again with the JSON object.")
                continue
            if patched == cur_src[name] and run == cmd:
                rec["result"] = "no change proposed"
                prompts[name] = "Your answer changes nothing. Answer again with the JSON object."
                continue
            prog = f"{name}-a{attempt}"
            ok, log = build(patched, prog, os.path.join(WORKDIR, "bin"))
            rec["run_command"] = run
            if not a.reference:
                with open(os.path.join(ROOT, OUT, f"{prog}.c"), "w") as fh:
                    fh.write(patched)
            if not ok:
                rec["result"] = "compile error"
                rec["compiler"] = log
                prompts[name] = (f"Your change did not compile with qcc for QNX 8.0:\n{log}\nThe source is back to "
                                 "the version before your change. Answer again with the JSON object.")
                continue
            pending[name] = (patched, run)
            for i in range(1, a.runs + 1):
                runs.append((f"{prog}-r{i}", prog, run))
        if not runs:
            if all(state[c[0]]["green"] for c in live):
                break
            continue
        outdir = session(WORKDIR, f"attempt{attempt}", runs)
        for c in live:
            name = c[0]
            if name not in pending:
                continue
            rec = state[name]["attempts"][-1]
            vs, graphs = [], []
            for i in range(1, a.runs + 1):
                v, g = verdict(outdir, f"{name}-a{attempt}-r{i}", c[4], c[5], c[7],
                               (f"{name}-a{attempt}", c[6].replace("@trace=4 ", "").split()[0]))
                vs.append(v)
                graphs.append(g)
            rec["runs"] = vs
            green = all(v["gate"] == "pass" and v["output_ok"] for v in vs)
            rec["result"] = "green" if green else "red"
            if green:
                state[name]["green"] = True
                state[name]["green_at"] = attempt
                continue
            bad = next(v for v in vs if not (v["gate"] == "pass" and v["output_ok"]))
            g = next((g for g in graphs if g), [])
            fb = [f"Your change was applied, built with qcc and run {a.runs} times on QNX 8.0 ({pending[name][1]}). "
                  f"{sum(v['gate'] == 'pass' and v['output_ok'] for v in vs)} of {a.runs} runs passed."]
            if bad["gate"] != "pass":
                fb.append("Still failing in a run: " + "; ".join(bad["failing"]))
            if not bad["output_ok"]:
                fb.append("The program's own output is wrong: " + bad["output"])
            if g:
                fb.append("Wait-for graph of that run:\n" + "\n".join("  " + x for x in g))
            fb.append("Your change stays applied. Propose the next change (edits against the current source) as the "
                      "JSON object.")
            prompts[name] = "\n".join(fb)
            cur_src[name] = pending[name][0]
            cmds[name] = pending[name][1]          # the model's command line stays for the next attempt

    total = len([c for c in cases if "void" not in state[c[0]] and not state[c[0]].get("no_answer")])
    no_answer = [n for n, st in state.items() if st.get("no_answer")]
    first = sum(1 for s in state.values() if s.get("green_at") == 1)
    anyg = sum(1 for s in state.values() if s["green"])
    model = "reference (the known fix)" if a.reference else os.environ.get("QGATE_LLM_MODEL", explain.DEFAULT_MODEL)
    summary = {"model": model, "cases": total,
               "green_first_attempt": first, f"green_within_{a.attempts}": anyg, "runs_per_attempt": a.runs,
               "no_answer_from_api": no_answer,
               "results": list(state.values())}
    stem = "reference" if a.reference else "results"
    path = os.path.join(ROOT, OUT, f"{stem}.json" if not a.only else f"{stem}-{'-'.join(a.only)}.json")
    with open(path, "w") as fh:
        json.dump(summary, fh, indent=1)
    print(f"green on the first attempt: {first}/{total}; within {a.attempts}: {anyg}/{total}"
          f"{f'; no API answer: {len(no_answer)}' if no_answer else ''}  -> {path}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

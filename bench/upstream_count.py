#!/usr/bin/env python3
"""Upstream before/after on QNX 8.0 (bench/scenarios/mosquitto-upstream.txt): gate every re-traced run and tabulate.

  python3 bench/upstream_count.py DIR [--json OUT.json]

DIR holds upstream-{before,after}-NN.txt (traceprinter) and .out (cbswap's own output, ending in qrun's
'[qrun: /data/opt/cbswap-<ver> exit N]' line) from scripts/retrace.py. 'before' runs link libmosquitto 2.0.20,
'after' runs 2.0.21 (third_party/mosquitto/cbswap.c; same source, both releases unmodified).

Gate: examples/lockorder.toml (deadlock check, mutex owners included). Expected: before = exit 1 with a two-thread
ring inside the cbswap process, after = exit 0.
Besides the gate, each run gets a cross-check from the raw THREAD events, without qgate's wait-for graph: the cbswap
threads that stayed in the MUTEX state for a second or longer in one stretch, and for how long.
Exit 0 only if 10 runs of each kind were found and every run got its expected gate exit.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from qgate import gate  # noqa: E402
from qgate.cli import redact_times  # noqa: E402
from qgate.trace import parse_file, thread_states  # noqa: E402

CONFIG = "examples/lockorder.toml"
NAME_RE = re.compile(r"^upstream-(before|after)-(\d{2})$")
EXPECT = {"before": (1, "2.0.20"), "after": (0, "2.0.21")}
RUNS = 10


def program_exit(path: str) -> str:
    with open(path, errors="replace") as fh:
        text = fh.read()
    m = re.findall(r"\[qrun: /data/opt/(\S+) exit (\d+)", text)
    s = re.findall(r"^cbswap: (OK|STALLED)[^\n]*", text, re.M)
    return (f"{m[-1][0]} exit {m[-1][1]}" if m else "no exit line") + (f" ({s[-1]})" if s else "")


def stuck_in_mutex(t, proc_prefix: str = "cbswap", min_ms: float = 1000.0) -> list[str]:
    """Raw cross-check: cbswap threads that stayed in the MUTEX state for min_ms or longer in one stretch (from a
    THMUTEX event to the thread's next state event, or the trace's end)."""
    pids = {p for p, n in t.proc_names.items() if n.startswith(proc_prefix)}
    since: dict[tuple[int, int], int] = {}
    longest: dict[tuple[int, int], int] = {}
    for e, pt, st in thread_states(t):
        if pt[0] not in pids:
            continue
        if pt in since:
            longest[pt] = max(longest.get(pt, 0), e.cycles - since.pop(pt))
        if st == "MUTEX":
            since[pt] = e.cycles
    t_end = t.events[-1].cycles
    for pt, c in since.items():
        longest[pt] = max(longest.get(pt, 0), t_end - c)
    out = []
    for pt, cyc in sorted(longest.items()):
        ms = cyc * 1000.0 / t.cycles_per_sec
        if ms >= min_ms:
            out.append(f"{t.proc_names[pt[0]]}[{pt[0]}]/t{pt[1]}")   # names only: no times in published files
    return out


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("dir")
    ap.add_argument("--json")
    a = ap.parse_args()
    cfg = gate.load_config(os.path.join(ROOT, CONFIG))
    runs, problems = [], []
    for f in sorted(os.listdir(a.dir)):
        name, ext = os.path.splitext(f)
        m = NAME_RE.match(name)
        if not m or ext not in (".txt", ".gz") or (ext == ".gz" and not name.endswith(".txt")):
            continue
        kind = m.group(1)
        t = parse_file(os.path.join(a.dir, f))
        checks, _ = gate.run_checks(t, cfg, None, "qemu")
        c = checks[0]
        code = 2 if any(x.status == "error" for x in checks) else (1 if any(x.status == "fail" for x in checks) else 0)   # as qgate.cli
        want, ver = EXPECT[kind]
        r = {"run": name, "libmosquitto": ver, "gate_exit": code, "verdict": redact_times(c.message),   # no times in published files (QNX licence 4.6(i))
             "program": program_exit(os.path.join(a.dir, name + ".out")), "raw_stuck_in_mutex": stuck_in_mutex(t)}
        if code != want:
            problems.append(f"{name}: gate exit {code}, expected {want}")
        runs.append(r)
        print(f"{name:20s} {ver}  gate exit {code}  {r['program']}\n    {c.message}\n    raw: {r['raw_stuck_in_mutex']}")
    for kind in EXPECT:
        n = sum(1 for r in runs if r["run"].startswith(f"upstream-{kind}-"))
        if n != RUNS:
            problems.append(f"{kind}: {n} runs found, expected {RUNS}")
    summary = {k: {"runs": sum(1 for r in runs if r["run"].startswith(f"upstream-{k}-")),
                   "gate_failed": sum(1 for r in runs if r["run"].startswith(f"upstream-{k}-") and r["gate_exit"] == 1),
                   "program_stalled": sum(1 for r in runs if r["run"].startswith(f"upstream-{k}-")
                                          and "STALLED" in r["program"])} for k in EXPECT}
    print(json.dumps(summary), "problems:", problems or "none")
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"config": CONFIG, "summary": summary, "problems": problems, "runs": runs}, fh, indent=1)
    return 0 if not problems else 1


if __name__ == "__main__":
    sys.exit(main())

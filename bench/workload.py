#!/usr/bin/env python3
"""Summarise re-traced runs of an unmodified workload (no planted bug): the gate's verdict per run, how much the
whole-system deadlock check examined, and how many of the clients' waits were deferred replies.

  python3 bench/workload.py CONFIG --run DIR:PLATFORM [--run DIR:PLATFORM ...] --client hackbench --server pipe \\
      [--json OUT.json] [--md OUT.md]

Each DIR holds <name>.txt (traceprinter) and <name>.out (the program's own output) from scripts/retrace.py.
A deferred reply here = a REPLY-blocked wait of a CLIENT thread during which, at some moment, every receiving thread
of SERVER was back in MsgReceive (the server could not have been what the client was stuck on).
Exit 0 only if every run was judged and none failed; exit 2 marks runs the gate could not judge (reported).
"""
from __future__ import annotations

import argparse
import glob
import json
import os
import re
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), ".."))
from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402


def deferred_waits(trace, client: str, server: str) -> dict:
    pn = trace.proc_names
    spids = {p for p, n in pn.items() if n == server}
    state: dict = {}
    since: dict = {}
    idle_seen: dict = {}
    waits = deferred = 0
    total = longest = 0.0

    def server_idle() -> bool:
        sts = [s for pt, s in state.items() if pt[0] in spids and s not in ("CREATE", "SIGWAITINFO")]
        return bool(sts) and all(s == "RECEIVE" for s in sts)

    for e in trace.events:
        if e.cls != "THREAD" or not e.name.startswith("TH"):
            continue
        pt = e.pid_tid()
        if not pt:
            continue
        st = e.name[2:]
        prev = state.get(pt)
        state[pt] = st
        if st in ("DEAD", "DESTROY"):
            state.pop(pt, None)
        us = trace.us(e.cycles - trace.t0)
        if pn.get(pt[0]) == client:
            if st == "REPLY" and prev != "REPLY":
                since[pt] = us
                idle_seen[pt] = server_idle()
            elif prev == "REPLY" and st != "REPLY" and pt in since:
                d = us - since.pop(pt)
                waits += 1
                total += d
                longest = max(longest, d)
                deferred += idle_seen.pop(pt, False)
        if pt[0] in spids and server_idle():
            for c in since:
                idle_seen[c] = True
    return {"reply_waits": waits, "deferred_replies": deferred, "wait_total_ms": round(total / 1000, 1),
            "longest_wait_ms": round(longest / 1000, 2)}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("config")
    ap.add_argument("--run", action="append", required=True, metavar="DIR:PLATFORM")
    ap.add_argument("--client", required=True)
    ap.add_argument("--server", required=True)
    ap.add_argument("--json")
    ap.add_argument("--md")
    a = ap.parse_args()
    cfg = gate.load_config(a.config)
    runs = []
    for spec in a.run:
        d, _, plat = spec.rpartition(":")
        if plat not in ("qemu", "qemu-icount", "hardware") or not os.path.isdir(d):
            sys.exit(f"bad --run {spec!r}")
        for txt in sorted(glob.glob(os.path.join(d, "*.txt"))):
            name = os.path.basename(txt)[:-4]
            t = parse_file(txt)
            checks, _ = gate.run_checks(t, cfg, None, plat)
            rc = 2 if any(c.status == "error" for c in checks) else 1 if any(c.status == "fail" for c in checks) else 0
            dl, _ = A.send_reply_deadlock(t)
            out = open(txt[:-4] + ".out", errors="replace").read() if os.path.exists(txt[:-4] + ".out") else ""
            own = [int(m) for m in re.findall(r"Max\s+(\d+)", out)]
            runs.append({"run": name, "platform": plat, "gate_exit": rc,
                         "procs_in_trace": sorted({a.client, "pmqtest"} & set(t.proc_names.values())),
                         "checks": {c.name: {"status": c.status, "value": c.value} for c in checks},
                         "deadlock_check": {k: dl[k] for k in ("deadlocks", "messages", "reply_edges", "send_edges_mapped")},
                         a.client: deferred_waits(t, a.client, a.server),
                         "program_exit": (re.findall(r"\[exit (\d+)\]", out) or ["?"])[-1],
                         "program_own_max_us": own})
    if not runs:
        sys.exit("no runs found")
    res = {"config": a.config, "client": a.client, "server": a.server, "runs": runs}
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(res, fh, indent=1)
    lines = [f"| run | QEMU | gate exit | deadlock check: messages paired | {a.client} waits on `{a.server}` | of them deferred replies | "
             "pmqtest wake-up p99, receiver #0 / #2 (µs) | programs' exit |", "|---|---|---|---|---|---|---|---|"]
    for r in runs:
        lat = [r["checks"].get(f"pmqtest receiver #{i} wake-up latency p99", {}).get("value") for i in (0, 2)]
        lat_s = " / ".join(f"{v:.2f}" if v is not None else "-" for v in lat)
        c = r[a.client]
        lines.append(f"| {r['run']} | {'-icount' if r['platform'] == 'qemu-icount' else 'TCG'} | {r['gate_exit']} | "
                     f"{r['deadlock_check']['messages']:,} | {c['reply_waits']:,} | {c['deferred_replies']:,} | {lat_s} | "
                     f"{r['program_exit']} |")
    md = "\n".join(lines) + "\n"
    if a.md:
        with open(a.md, "w") as fh:
            fh.write(md)
    print(md, end="")
    return 1 if any(r["gate_exit"] == 1 for r in runs) else 2 if any(r["gate_exit"] == 2 for r in runs) else 0


if __name__ == "__main__":
    sys.exit(main())

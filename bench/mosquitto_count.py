#!/usr/bin/env python3
"""Eclipse Mosquitto on QNX 8.0 (unmodified, bench/scenarios/mosquitto*.txt): gate every re-traced run and tabulate.

  python3 bench/mosquitto_count.py --run DIR:PLATFORM [--run DIR:PLATFORM ...] [--json OUT.json] [--md OUT.md]

Each DIR holds <layout>-NN.txt (traceprinter), <layout>-NN.out and <layout>-NN.bg0..3 (each program's own output,
ending in qrun's '[qrun: PROGRAM exit N]' line) from scripts/retrace.py. PLATFORM is qemu or qemu-icount.
Layouts: above (control clients at 30/25, above io-sock's 21), below (20/15), iosock40 (30/25, io-sock at 40).

Besides the gate verdict, each run gets a cross-check computed straight from the raw events, without qgate's chain
code: for every MsgSend() of the control subscriber to io-sock, the time from the send to io-sock receiving it, and
whether a thread of a lower priority than the subscriber ran in between (outside io-sock).
Exit 0 only if every expected run was found and every run got its layout's expected gate exit.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

ROOT = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..")
sys.path.insert(0, ROOT)
from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402

# layout -> (gate config, control sub prio, gate exit expected)
LAYOUTS = {
    "above": ("examples/mosquitto.toml", 30, 1),
    "below": ("examples/mosquitto-below.toml", 20, 0),
    "iosock40": ("examples/mosquitto.toml", 30, 0),
}
RUNS = 5
NAME_RE = re.compile(r"^(above|below|iosock40)-(\d{2})$")


def program_exits(d: str, name: str) -> dict:
    out = {}
    for f in sorted(os.listdir(d)):
        if f.startswith(name + ".bg") or f == name + ".out":
            with open(os.path.join(d, f), errors="replace") as fh:
                m = re.findall(r"\[qrun: /data/opt/(\S+) exit (\d+)", fh.read())
            out[f.rsplit(".", 1)[1]] = f"{m[-1][0]} {m[-1][1]}" if m else "no exit line"
    return out


def cross_check(t, sub_prio: int) -> dict:
    """Independent of analyze.blocking_chain: each control-subscriber MsgSend to io-sock, from the send to io-sock's
    REC_MESSAGE for it; who ran in between."""
    sel = A.ThreadSel("ctl_sub", proc="mosquitto_sub", tid=1, prio=sub_prio)
    vpt = sel.resolve(t)
    iosock = {p for p, n in t.proc_names.items() if n == "io-sock"}
    sends = delayed = 0
    worst = 0.0
    iosock_prios: dict[int, int] = {}
    open_send = None          # (rcvid, server pid, t_send, lower-prio thread ran?)
    running = None
    for e in t.events:
        if e.cls == "THREAD":
            pt = e.pid_tid()
            if pt and pt[0] in iosock and "priority" in e.params:
                p = int(e.params["priority"], 0)
                iosock_prios[p] = iosock_prios.get(p, 0) + 1
            if e.name == "THRUNNING" and pt:
                running = (pt, int(e.params.get("priority", "0"), 0))
                if open_send and pt[0] not in iosock and pt != vpt and 0 < running[1] < sub_prio:
                    open_send[3] = True
            continue
        if e.cls != "COMM" or e.name not in ("SND_MESSAGE", "REC_MESSAGE"):
            continue
        try:
            key = (int(e.params["rcvid"], 0), int(e.params["pid"], 0))
        except (KeyError, ValueError):
            continue
        if e.name == "SND_MESSAGE" and running and running[0] == vpt and key[1] in iosock:
            open_send = [key[0], key[1], e.cycles, False]
        elif e.name == "REC_MESSAGE" and open_send and (open_send[0], open_send[1]) == key:
            sends += 1
            dt = t.us(e.cycles - open_send[2])
            if open_send[3]:
                delayed += 1
                worst = max(worst, dt)
            open_send = None
    return {"sends_to_iosock": sends, "lower_prio_ran_before_receive": delayed,
            "longest_such_us": round(worst, 1), "iosock_thread_priorities": dict(sorted(iosock_prios.items()))}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="append", required=True, help="DIR:PLATFORM")
    ap.add_argument("--json")
    ap.add_argument("--md")
    a = ap.parse_args()
    runs, bad = [], 0
    for spec in a.run:
        d, _, plat = spec.rpartition(":")
        if not d or plat not in ("qemu", "qemu-icount") or not os.path.isdir(d):
            sys.exit(f"bad --run {spec!r}")
        names = sorted(f[:-4] for f in os.listdir(d) if f.endswith(".txt") and NAME_RE.match(f[:-4]))
        layouts = {NAME_RE.match(n).group(1) for n in names}
        if len(layouts) != 1 or len(names) != RUNS:
            sys.exit(f"{d}: expected {RUNS} runs of one layout, found {names}")
        lay = layouts.pop()
        cfgp, sub_prio, want = LAYOUTS[lay]
        cfg = gate.load_config(os.path.join(ROOT, cfgp))
        for name in names:
            t = parse_file(os.path.join(d, name + ".txt"))
            checks, _ = gate.run_checks(t, cfg, None, plat)
            rc = 2 if any(c.status == "error" for c in checks) else 1 if any(c.status == "fail" for c in checks) else 0
            bad += rc != want
            r = {"run": name, "layout": lay, "platform": plat, "config": cfgp, "gate_exit": rc, "expected": want,
                 "program_exits": program_exits(d, name)}
            r["workload_completed"] = all(v.endswith(" 0") for v in r["program_exits"].values()) and \
                len(r["program_exits"]) == 5
            for c in checks:
                det = {k: v for k, v in c.detail.items() if k in (
                    "windows", "total_us", "longest_us", "longest_chain", "victim_waits", "victim_waits_followed",
                    "followed_to", "ran_instead_us", "ran_instead_by_process", "messages", "reply_edges", "send_edges_mapped", "mutex_waits",
                    "deadlocks", "p99", "max", "n")}
                r.setdefault("checks", {})[c.name] = {"status": c.status, "value": c.value, **det}
            r["cross_check"] = cross_check(t, sub_prio)
            runs.append(r)
            print(f"{d.rstrip('/').split('/')[-2]}/{name}: gate exit {rc} (want {want}), workload "
                  f"{'completed' if r['workload_completed'] else 'NOT completed'}, cross-check {r['cross_check']}")
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"runs": runs}, fh, indent=1)
    if a.md:
        lines = ["| layout | QEMU | runs | gate exit 0 / 1 / 2 | chain windows (sub), min..max | sub sends delayed by a lower-priority thread (cross-check) | workload completed |",
                 "|---|---|---|---|---|---|---|"]
        groups: dict = {}
        for r in runs:
            groups.setdefault((r["layout"], r["platform"]), []).append(r)
        for (lay, plat), rs in groups.items():
            ex = [sum(r["gate_exit"] == k for r in rs) for k in (0, 1, 2)]
            w = [r["checks"]["control subscriber blocking chain inversion"].get("windows", 0) for r in rs]
            cc = [f"{r['cross_check']['lower_prio_ran_before_receive']}/{r['cross_check']['sends_to_iosock']}" for r in rs]
            lines.append(f"| {lay} | {'-icount' if plat == 'qemu-icount' else 'TCG'} | {len(rs)} | {ex[0]} / {ex[1]} / {ex[2]} "
                         f"| {min(w)}..{max(w)} | {', '.join(cc)} | {sum(r['workload_completed'] for r in rs)}/{len(rs)} |")
        with open(a.md, "w") as fh:
            fh.write("\n".join(lines) + "\n")
    print(f"{len(runs)} runs, {bad} with an unexpected gate exit")
    return 1 if bad or not runs else 0


if __name__ == "__main__":
    sys.exit(main())

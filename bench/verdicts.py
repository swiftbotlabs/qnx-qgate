#!/usr/bin/env python3
"""Run qgate on every re-traced build and tabulate: how many broken builds each check caught, how many fixed builds
it flagged.

  python3 bench/verdicts.py OUT_DIR [--json bench/retrace-results.json] [--md bench/RESULTS.md]

OUT_DIR is what bench/retrace_all.sh wrote (one sub-directory of traceprinter .txt files per scenario file).
A scenario named *-broken-* or *-bad-* must make qgate exit 1; *-fixed-* or *-good-* must make it exit 0.
Exit status: 0 only if every expectation held and no file was missing (a missing or unreadable trace fails).
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, ".."))

from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402

# scenario file -> (config, platform, what the bad builds have, checks that must catch it)
SETS = {
    "deadlock": ("examples/deadlock.toml", "qemu", "Send/Reply ring (K = 2..6 processes)", ["no Send/Reply deadlock"]),
    "irq": ("examples/irq.toml", "qemu", "interrupt handler below a CPU load", ["handler missed interrupts"]),
    "pulse": ("examples/pulse.toml", "qemu", "pulse consumer slower than producer", ["consumer keeps up with its pulses"]),
    "pistress-good": ("examples/pi_stress.toml", "qemu", None, None),
    "pistress-bad": ("examples/pi_stress.toml", "qemu", "rt-tests pi_stress, mutex without priority inheritance",
                     ["high priority inversion", "high blocking chain inversion"]),
    "cyclictest": ("examples/cyclictest.toml", "qemu-icount", "rt-tests cyclictest priority below a CPU load",
                   ["timer interrupt -> cyclictest thread, max"]),
    "rtdemo": ("examples/rtdemo.toml", "qemu", "rtdemo --no-pi, direct and behind a server",
               ["ctrl priority inversion", "ctrl blocking chain inversion"]),
    "lockorder": ("examples/lockorder.toml", "qemu", "two mutexes taken in opposite orders (AB-BA)",
                  ["no deadlock (mutexes or Send/Reply)"]),
}
SCEN_RE = re.compile(r"^\s*([A-Za-z0-9_.-]+)\s*\|\s*(.*)$")


def scenario_cmds(name: str) -> dict[str, str]:
    out = {}
    with open(os.path.join(HERE, "scenarios", f"{name}.txt")) as fh:
        for line in fh:
            m = SCEN_RE.match(line)
            if m and not line.lstrip().startswith("#"):
                out[m.group(1)] = m.group(2).strip()
    return out


def own_output(path: str) -> dict:
    """What the program itself said: its exit status and, for rt-tests, its own verdict or latency."""
    d: dict = {}
    if not os.path.isfile(path):
        return d
    with open(path, errors="replace") as fh:
        text = fh.read()
    m = re.search(r"\[exit (\d+)\]", text)
    if m:
        d["exit"] = int(m.group(1))
    m = re.search(r"Total inversion performed: (\d+)", text)
    if m:
        d["pi_stress_inversions"] = int(m.group(1))
    if "WATCHDOG" in text or "deadlocked" in text:
        d["pi_stress_watchdog"] = True
    m = re.search(r"Min:\s*(\d+)\s+Act:\s*(\d+)\s+Avg:\s*(\d+)\s+Max:\s*(\d+)", text)
    if m:
        d["cyclictest_max_us"] = int(m.group(4))
        d["cyclictest_avg_us"] = int(m.group(3))
    m = re.search(r"^qfaults: .*$", text, re.M)
    if m:
        d["line"] = m.group(0)
    return d


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("out")
    ap.add_argument("--json")
    ap.add_argument("--md")
    a = ap.parse_args()
    rows, problems = [], []
    for sname, (cfg_path, platform, _, _) in SETS.items():
        cmds = scenario_cmds(sname)
        cfg = gate.load_config(os.path.join(HERE, "..", cfg_path))
        for run, cmd in cmds.items():
            want = 1 if ("-broken-" in run or "-bad-" in run) else 0
            txt = os.path.join(a.out, sname, f"{run}.txt")
            row = {"set": sname, "run": run, "command": cmd, "config": cfg_path, "platform": platform,
                   "expected_exit": want, "own": own_output(os.path.join(a.out, sname, f"{run}.out"))}
            try:
                tr = parse_file(txt)
                checks, _ = gate.run_checks(tr, cfg, None, platform)
            except (OSError, ValueError) as ex:
                row["error"] = str(ex)
                problems.append(f"{run}: {ex}")
                rows.append(row)
                continue
            rc = 2 if any(c.status == "error" for c in checks) else 1 if any(c.status == "fail" for c in checks) else 0
            row["qgate_exit"] = rc
            row["events"] = len(tr.events)
            row["checks"] = {c.name: {"status": c.status, "value": c.value, "message": c.message} for c in checks}
            if rc != want:
                problems.append(f"{run}: qgate exit {rc}, expected {want}")
            rows.append(row)
    summary = []
    for sname, (_, platform, what, catchers) in SETS.items():
        if what is None:
            continue
        group = [r for r in rows if r["set"] in (sname, sname.replace("-bad", "-good"))]
        bad = [r for r in group if r["expected_exit"] == 1]
        good = [r for r in group if r["expected_exit"] == 0]
        caught = [r for r in bad if r.get("qgate_exit") == 1
                  and any(r["checks"].get(c, {}).get("status") == "fail" for c in catchers)]
        flagged = [r for r in good if r.get("qgate_exit") != 0]
        summary.append({"set": sname.replace("-bad", ""), "bug": what, "platform": platform, "checks": catchers,
                        "broken_runs": len(bad), "broken_caught": len(caught),
                        "fixed_runs": len(good), "fixed_flagged": len(flagged)})
    result = {"summary": summary, "runs": rows, "problems": problems}
    if a.json:
        with open(a.json, "w") as fh:
            json.dump(result, fh, indent=1, sort_keys=True)
            fh.write("\n")
    lines = ["| bug planted | gate check(s) | broken builds caught | fixed builds flagged | platform |",
             "|---|---|---|---|---|"]
    for s in summary:
        lines.append(f"| {s['bug']} | {', '.join('`' + c + '`' for c in s['checks'])} | "
                     f"**{s['broken_caught']}/{s['broken_runs']}** | **{s['fixed_flagged']}/{s['fixed_runs']}** | "
                     f"{s['platform']} |")
    table = "\n".join(lines)
    print(table)
    if a.md:
        with open(a.md, "w") as fh:
            fh.write(table + "\n")
    for p in problems:
        print(f"PROBLEM {p}", file=sys.stderr)
    n = len(rows)
    if n == 0 or problems:
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

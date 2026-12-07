#!/usr/bin/env python3
"""False-positive count on unmodified workloads (no planted bug): gate every re-traced run with its workload's config
and count clean passes (exit 0), false positives (exit 1) and runs the gate could not judge (exit 2, never a pass).

  python3 bench/clean_count.py --run DIR:PLATFORM [--run DIR:PLATFORM ...] [--json OUT.json] [--md OUT.md]

Each DIR holds <prefix>-NN.txt (traceprinter) and <prefix>-NN.out (the program's own output) from scripts/retrace.py
with bench/scenarios/clean-workloads.txt. PLATFORM is qemu or qemu-icount. The prefix picks the config (WORKLOADS).
Exit 0 only if every expected run was found and judged and none failed.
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
from qgate.trace import parse_file  # noqa: E402

# scenario prefix -> (program, gate config)
WORKLOADS = {
    "pt": ("ptsematest", "examples/ptsematest.toml"),
    "sw": ("sigwaittest", "examples/sigwaittest.toml"),
    "sg": ("signaltest", "examples/signaltest.toml"),
    "mg": ("rt-migrate-test", "examples/rt-migrate-test.toml"),
}
RUNS_PER_WORKLOAD = 5
NAME_RE = re.compile(r"^(pt|sw|sg|mg)-(\d{2})$")


def judge(path: str, cfg: dict, plat: str) -> tuple[int, list]:
    checks, _ = gate.run_checks(parse_file(path), cfg, None, plat)
    rc = 2 if any(c.status == "error" for c in checks) else 1 if any(c.status == "fail" for c in checks) else 0
    return rc, checks


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--run", action="append", required=True, help="DIR:PLATFORM")
    ap.add_argument("--json")
    ap.add_argument("--md")
    a = ap.parse_args()
    cfgs = {k: gate.load_config(os.path.join(ROOT, c)) for k, (_, c) in WORKLOADS.items()}
    runs = []
    for spec in a.run:
        d, _, plat = spec.rpartition(":")
        if not d or plat not in ("qemu", "qemu-icount") or not os.path.isdir(d):
            sys.exit(f"bad --run {spec!r}")
        for w in WORKLOADS:
            for i in range(1, RUNS_PER_WORKLOAD + 1):
                name = f"{w}-{i:02d}"
                txt = os.path.join(d, name + ".txt")
                r = {"run": name, "workload": WORKLOADS[w][0], "platform": plat}
                if not os.path.isfile(txt) or os.path.getsize(txt) == 0:
                    r.update(gate_exit=2, note="no trace")       # a missing run is never a pass
                else:
                    rc, checks = judge(txt, cfgs[w], plat)
                    r.update(gate_exit=rc, checks={c.name: {"status": c.status, "value": c.value} for c in checks},
                             failed=[f"{c.name}: {c.message}" for c in checks if c.status in ("fail", "error")])
                    try:
                        with open(os.path.join(d, name + ".out"), errors="replace") as fh:
                            r["program_exit"] = (re.findall(r"\[exit (\d+)\]", fh.read()) or ["?"])[-1]
                    except OSError:
                        r["program_exit"] = "?"
                runs.append(r)
    table: dict = {}
    for r in runs:
        row = table.setdefault((r["workload"], r["platform"]), [0, 0, 0])
        row[r["gate_exit"]] += 1
    lines = ["| workload | QEMU | runs | pass (exit 0) | false positive (exit 1) | not judged (exit 2) |",
             "|---|---|---|---|---|---|"]
    tot = [0, 0, 0]
    for (w, p), (ok, fp, nj) in table.items():
        lines.append(f"| {w} | {'-icount' if p == 'qemu-icount' else 'TCG'} | {ok + fp + nj} | {ok} | {fp} | {nj} |")
        tot = [tot[0] + ok, tot[1] + fp, tot[2] + nj]
    lines.append(f"| **all** | | **{sum(tot)}** | **{tot[0]}** | **{tot[1]}** | **{tot[2]}** |")
    for r in runs:
        if r["gate_exit"]:
            lines.append(f"- {r['run']} ({r['platform']}): exit {r['gate_exit']}: "
                         + ("; ".join(r.get("failed", [])) or r.get("note", "")))
    md = "\n".join(lines) + "\n"
    print(md, end="")
    if a.md:
        with open(a.md, "w") as fh:
            fh.write(md)
    if a.json:
        with open(a.json, "w") as fh:
            json.dump({"totals": dict(zip(("pass", "false_positive", "not_judged"), tot)), "runs": runs}, fh, indent=1)
    return 1 if tot[1] else 2 if tot[2] else 0


if __name__ == "__main__":
    sys.exit(main())

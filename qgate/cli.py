"""qgate: a real-time timing regression gate for QNX 8.0 kernel traces.

  qgate check  TRACE.txt -c qgate.toml [-b baseline.json] [--junit out.xml] [--html report.html] [--json m.json]
  qgate baseline TRACE.txt -c qgate.toml -o baseline.json
  qgate summary TRACE.txt

TRACE is a binary .kev from `tracelogger -w` (decoded with the SDP's own traceprinter, which must be on PATH),
or its `traceprinter` text output, plain or .gz/.xz. The kind is detected from the content.
Exit code: 0 pass, 1 a check failed, 2 a check could not be evaluated or bad input.
"""
from __future__ import annotations

import argparse
import collections
import sys

from . import gate, report
from .trace import parse_file


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(prog="qgate", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    for name in ("check", "baseline"):
        p = sub.add_parser(name)
        p.add_argument("trace", nargs="+" if name == "baseline" else None)
        p.add_argument("-c", "--config", required=True)
        p.add_argument("--platform", default="hardware", choices=["hardware", "qemu", "qemu-icount"],
                       help="qemu: checks marked on=\"hardware\" are reported but do not fail; qemu-icount: QEMU ran "
                            "with -icount (deterministic guest clock), so they are enforced in virtual time")
        p.add_argument("--cycles-per-sec", type=int)
        if name == "check":
            p.add_argument("-b", "--baseline")
            p.add_argument("--junit")
            p.add_argument("--html")
            p.add_argument("--json")
        else:
            p.add_argument("-o", "--out", required=True)
    p = sub.add_parser("summary")
    p.add_argument("trace")
    p.add_argument("--cycles-per-sec", type=int)
    a = ap.parse_args(argv)

    if a.cmd == "baseline":
        cfg = gate.load_config(a.config)
        runs, bad = [], 0
        for path in a.trace:
            try:
                t = parse_file(path, a.cycles_per_sec)
            except (OSError, ValueError) as ex:
                print(f"qgate: {path}: {ex}", file=sys.stderr)
                return 2
            cks, _ = gate.run_checks(t, cfg, None, "hardware")
            for c in cks:
                if c.value is None:
                    bad += 1
                    print(f"qgate: {path}: cannot baseline {c.name}: {c.message}", file=sys.stderr)
            runs.append(gate.baseline_from(cks))
        gate.save_json(a.out, gate.merge_baselines(runs))
        print(f"baseline written: {a.out} (median of {len(runs)} run(s))")
        return 2 if bad else 0

    try:
        tr = parse_file(a.trace, a.cycles_per_sec)
    except (OSError, ValueError) as ex:
        print(f"qgate: {ex}", file=sys.stderr)
        return 2
    if not tr.events:
        print("qgate: no events parsed (is this traceprinter output?)", file=sys.stderr)
        return 2
    for w in tr.warnings[:5]:
        print(f"qgate: warning: {w}", file=sys.stderr)

    if a.cmd == "summary":
        cnt = collections.Counter(f"{e.cls}:{e.name}" for e in tr.events)
        print(f"{len(tr.events)} events, {tr.us(tr.events[-1].cycles - tr.t0) / 1000:.2f} ms, {tr.cycles_per_sec} cycles/s")
        print("processes:", ", ".join(f"{p}={n}" for p, n in sorted(tr.proc_names.items())))
        for k, v in cnt.most_common(25):
            print(f"  {v:8d}  {k}")
        return 0

    cfg = gate.load_config(a.config)
    base = None
    if a.cmd == "check" and a.baseline:
        import json
        with open(a.baseline) as fh:
            base = json.load(fh)
    checks, spans = gate.run_checks(tr, cfg, base, a.platform)

    title = cfg.get("title", "QNX timing gate")
    for c in checks:
        print(f"{c.status.upper():5s} {c.name}: {c.message}")
    if a.junit:
        with open(a.junit, "w") as fh:
            fh.write(report.junit(checks))
    if a.html:
        with open(a.html, "w") as fh:
            labels = {}
            for sel in gate._threads(cfg).values():
                pt = sel.resolve(tr)
                if pt:
                    labels[pt] = sel.label
            fh.write(report.html_report(tr, checks, spans, title, labels=labels))
    if a.json:
        gate.save_json(a.json, {"checks": [c.__dict__ for c in checks]})
    if any(c.status == "error" for c in checks):
        return 2
    return 1 if any(c.status == "fail" for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())

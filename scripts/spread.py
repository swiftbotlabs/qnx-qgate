#!/usr/bin/env python3
"""Run-to-run spread of qgate's metrics over several captures of the same scenario.

  scripts/spread.py -c examples/rtdemo.toml GROUP=FILE[,FILE...] [GROUP=...]

Prints one Markdown table per group (one row per metric: min, median, max, max-min, max/min) so the effect
of a capture setting (for example QEMU -icount) on timing noise can be read off committed traces.
"""
import argparse
import os
import statistics
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402


def metrics(path: str, cfg: dict) -> dict[str, float]:
    checks, _ = gate.run_checks(parse_file(path), cfg, None, "hardware")
    out = {}
    for c in checks:
        if c.value is not None:
            out[c.name] = c.value
        if c.kind == "kernel_call" and "p99" in c.detail:
            out[c.name.replace("p50", "p99")] = c.detail["p99"]
        if c.kind == "periodic" and "response_us" in c.detail:
            out["ctrl response time p99 (us)"] = c.detail["response_us"]["p99"]
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("-c", "--config", required=True)
    ap.add_argument("groups", nargs="+", metavar="GROUP=FILE[,FILE...]")
    a = ap.parse_args()
    cfg = gate.load_config(a.config)
    for g in a.groups:
        label, _, files = g.partition("=")
        paths = [p for p in files.split(",") if p]
        if len(paths) < 2:
            print(f"spread: group {label!r} needs at least 2 traces", file=sys.stderr)
            return 2
        runs = [metrics(p, cfg) for p in paths]
        keys = [k for k in runs[0] if all(k in r for r in runs)]
        print(f"\n{label}: {len(paths)} runs\n")
        print("| metric | min | median | max | max-min | max/min |")
        print("|---|---:|---:|---:|---:|---:|")
        for k in keys:
            xs = [r[k] for r in runs]
            lo, hi = min(xs), max(xs)
            ratio = f"{hi / lo:.2f}" if lo > 0 else ("1.00" if hi == 0 else "inf")
            print(f"| {k} | {lo:g} | {statistics.median(xs):g} | {hi:g} | {hi - lo:.3g} | {ratio} |")
    return 0


if __name__ == "__main__":
    sys.exit(main())

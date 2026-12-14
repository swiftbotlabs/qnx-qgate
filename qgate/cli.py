"""qgate: a real-time timing regression gate for QNX 8.0 kernel traces.

  qgate check  TRACE.txt -c qgate.toml [-b baseline.json] [--junit out.xml] [--html report.html] [--json m.json]
  qgate baseline TRACE.txt -c qgate.toml -o baseline.json
  qgate summary TRACE.txt

TRACE is a binary .kev from `tracelogger -w` (decoded by qgate itself: no SDP needed),
or its `traceprinter` text output, plain or .gz/.xz. The kind is detected from the content.
Exit code: 0 pass, 1 a check failed, 2 a check could not be evaluated or bad input.
"""
from __future__ import annotations

import argparse
import re
import collections
import sys

from . import gate, report
from .trace import parse_file


_TIME_RE = re.compile(r"-?\d[\d,]*(?:\.\d+)?(?:e[+-]?\d+)?\s?(?:us|µs|ms)\b")
_BASE_RE = re.compile(r"\(baseline -?\d[\d.,]*(?:e[+-]?\d+)?\)")


def redact_times(msg: str) -> str:
    """Drop time values from a check message; keep verdicts, counts, limits' units and the chain text."""
    def one(m: re.Match) -> str:  # a zero (no inversion, a limit of 0) is a verdict, not a measurement
        return m.group(0) if re.fullmatch(r"-?0(?:\.0+)?\s?(?:us|µs|ms)", m.group(0)) else "‹t›"
    msg = _BASE_RE.sub("(baseline ‹t›)", _TIME_RE.sub(one, msg))
    return re.sub(r"\b[1-9][\d,]* misses\b", "‹n› misses", msg)  # a deadline-miss count is a timing result too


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
            p.add_argument("--no-times", action="store_true",
                           help="print verdicts, counts and blocking chains but no time values (for text you publish: "
                                "the QNX licence, 4.6(i), bars publishing performance results without BlackBerry's approval)")
        else:
            p.add_argument("-o", "--out", required=True)
    p = sub.add_parser("explain", help="ask a language model why the gate failed and how to fix it (verdict unchanged)")
    p.add_argument("trace")
    p.add_argument("-c", "--config", required=True)
    p.add_argument("-b", "--baseline")
    p.add_argument("--platform", default="hardware", choices=["hardware", "qemu", "qemu-icount"])
    p.add_argument("--cycles-per-sec", type=int)
    p.add_argument("--source", action="append", default=[], help="source file to show the model (repeatable)")
    p.add_argument("--context", action="append", default=[], help="how the system was run, e.g. the command line (repeatable)")
    p.add_argument("--no-comments", action="store_true", help="strip comments from --source files")
    p.add_argument("--prompt-only", action="store_true", help="print the prompt, send nothing")
    p.add_argument("--patch", action="store_true",
                   help="ask for exact find/replace edits (and/or a new command line), check they apply to --source, "
                        "and with --apply DIR write the patched files there; rebuild, re-trace and `qgate check` decide")
    p.add_argument("--apply", metavar="DIR", help="with --patch: write the patched --source files into DIR")
    p.add_argument("--json", help="write the model's answer here")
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
    if a.cmd in ("check", "explain") and a.baseline:
        import json
        with open(a.baseline) as fh:
            base = json.load(fh)
    checks, spans = gate.run_checks(tr, cfg, base, a.platform)

    if a.cmd == "explain":
        from . import explain
        labels = {}
        for sel in gate._threads(cfg).values():
            pt = sel.resolve(tr)
            if pt:
                labels[pt] = sel.label
        for c in checks:
            print(f"{c.status.upper():5s} {c.name}: {redact_times(c.message)}")
        if not any(c.status in ("fail", "error") for c in checks):
            print("qgate explain: the gate passed; nothing to explain")
            return 0
        prompt = explain.build_prompt(tr, checks, spans, labels, a.source, redact_times, a.context, a.no_comments)
        if a.prompt_only:
            print("\n" + prompt)
            return 1
        try:
            ans = explain.ask_patch(prompt)[0] if a.patch else explain.ask(prompt)
        except (OSError, ValueError, KeyError) as ex:
            print(f"qgate explain: {ex}", file=sys.stderr)
            return 2
        if a.patch:
            import os
            srcs = {}
            for path in a.source:
                with open(path, encoding="utf-8", errors="replace") as fh:
                    txt = fh.read()
                srcs[os.path.basename(path)] = explain.strip_comments(txt) if a.no_comments else txt
            print(f"\nmodel {ans.get('model')} (advice only; the verdict above is qgate's, from the trace)")
            print(f"cause: {ans.get('cause')}")
            for ed in ans.get("edits") or []:
                print(f"--- {ed.get('file')}: replace\n{ed.get('find')}\n+++ with\n{ed.get('replace')}")
            if ans.get("run"):
                print(f"run as: {ans['run']}")
            print(f"keeps: {ans.get('keeps')}")
            try:
                patched = explain.apply_edits(srcs, ans.get("edits") or [])
            except ValueError as ex:
                print(f"qgate explain: the edits do not apply: {ex}", file=sys.stderr)
                patched = None
            if patched and a.apply:
                os.makedirs(a.apply, exist_ok=True)
                for name, txt in patched.items():
                    with open(os.path.join(a.apply, name), "w") as fh:
                        fh.write(txt)
                print(f"patched sources written to {a.apply}/")
            print("confirm: rebuild, re-trace, then run `qgate check` on the new trace (scripts/fix_loop.py does all of it)")
            if a.json:
                gate.save_json(a.json, {"answer": ans, "applies": patched is not None})
            return 1
        print(f"\nmodel {ans.get('model')} (advice only; the verdict above is qgate's, from the trace)")
        print(f"cause: {ans.get('cause')}")
        print(f"fix ({ans.get('fix_file')}):\n{ans.get('fix')}")
        print(f"should turn PASS: {', '.join(ans.get('expect_pass') or [])}  confidence: {ans.get('confidence')}")
        print("confirm: apply the fix, rebuild, re-trace, then run `qgate check` on the new trace")
        if a.json:
            shown = [dict(c.__dict__, message=redact_times(c.message),  # no measured times in a file you may share
                          value=c.value if not c.value else None, baseline=None) for c in checks]
            gate.save_json(a.json, {"checks": shown, "answer": ans})
        return 1

    title = cfg.get("title", "QNX timing gate")
    for c in checks:
        print(f"{c.status.upper():5s} {c.name}: {redact_times(c.message) if a.no_times else c.message}")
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
            fh.write(report.html_report(tr, checks, spans, title, labels=labels,
                                        redact=redact_times if a.no_times else None))
    if a.json:
        gate.save_json(a.json, {"checks": [c.__dict__ for c in checks]})
    if any(c.status == "error" for c in checks):
        return 2
    return 1 if any(c.status == "fail" for c in checks) else 0


if __name__ == "__main__":
    sys.exit(main())

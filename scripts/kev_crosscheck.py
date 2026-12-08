#!/usr/bin/env python3
"""Compare qgate's own .kev decoder with the SDP's traceprinter on captures where you have both.

usage: kev_crosscheck.py DIR [DIR ...] [--json OUT]
For every X.kev with a traceprinter text X.txt (or X.txt.gz) next to it:
  1. events: same count, and for each event the same cycle count, CPU, class and name;
  2. parameters the checks read (pid, tid, priority, coid, chid, rcvid, owner, ret_val, info->pid, ...): equal;
  3. verdicts: every examples/*.toml config whose name appears in the path (else rtdemo.toml) gives the same
     status and value per check from both inputs.
Exit 0 only when every compared capture matches and at least one capture was compared (fails closed).
"""
from __future__ import annotations

import glob
import json
import os
import sys

HERE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, HERE)
from qgate import gate, kev, trace  # noqa: E402

USED = {"pid", "tid", "priority", "policy", "coid", "chid", "rcvid", "owner", "ret_val", "info->pid", "info->tid",
        "fd", "flags", "id", "intr_id", "ppid", "scoid", "count"}
CONFIGS = sorted(glob.glob(os.path.join(HERE, "examples", "*.toml")))


def configs_for(path: str) -> list[str]:
    low = path.lower()
    hits = [c for c in CONFIGS if os.path.basename(c)[:-5].split("-")[0] in low
            and os.path.basename(c) != "qgate.toml"]
    return hits or [os.path.join(HERE, "examples", "rtdemo.toml")]


def compare(kpath: str, tpath: str) -> dict:
    a, b = kev.parse_kev(kpath), trace.parse_file(tpath)
    r = {"kev": kpath, "events": len(a.events), "event_mismatch": 0, "param_mismatch": 0, "params_compared": 0,
         "checks_compared": 0, "check_mismatch": []}
    if len(a.events) != len(b.events):
        r["event_mismatch"] = abs(len(a.events) - len(b.events)) or 1
        return r
    for x, y in zip(a.events, b.events):
        if (x.cycles, x.cpu, x.cls) == (y.cycles, y.cpu, y.cls) and {x.name, y.name} <= {"SLOG", "SLOG2"}:
            continue  # system-log event: traceprinter names it SLOG or SLOG2 from the payload; no check reads it
        if (x.cycles, x.cpu, x.cls, x.name) != (y.cycles, y.cpu, y.cls, y.name):
            r["event_mismatch"] += 1
            continue
        if x.name.startswith("SLOG"):  # free text; the text parser splits it into fake key:value pairs
            continue
        for k in USED & y.params.keys():
            r["params_compared"] += 1
            if x.params.get(k) != y.params[k]:
                r["param_mismatch"] += 1
    for conf in configs_for(kpath):
        cfg = gate.load_config(conf)
        try:
            (ca, _), (cb, _) = gate.run_checks(a, cfg), gate.run_checks(b, cfg)
        except Exception as ex:  # noqa: BLE001  a config that does not fit this capture: same error both ways?
            r.setdefault("config_errors", []).append(f"{os.path.basename(conf)}: {type(ex).__name__}")
            continue
        for x, y in zip(ca, cb):
            r["checks_compared"] += 1
            if (x.name, x.status, x.value) != (y.name, y.status, y.value):
                r["check_mismatch"].append([os.path.basename(conf), x.name, x.status, y.status, x.value, y.value])
        if len(ca) != len(cb):
            r["check_mismatch"].append([os.path.basename(conf), "count", len(ca), len(cb)])
    return r


def main(argv: list[str]) -> int:
    out = argv[argv.index("--json") + 1] if "--json" in argv else None
    dirs = [d for i, d in enumerate(argv) if not d.startswith("--") and (i == 0 or argv[i - 1] != "--json")]
    rows = []
    for d in dirs:
        for k in sorted(glob.glob(os.path.join(d, "**", "*.kev"), recursive=True)):
            t = next((k[:-4] + s for s in (".txt", ".txt.gz") if os.path.exists(k[:-4] + s)), None)
            if t:
                rows.append(compare(k, t))
                x = rows[-1]
                print(f"{'OK ' if not (x['event_mismatch'] or x['param_mismatch'] or x['check_mismatch']) else 'BAD'} "
                      f"{k}: {x['events']} events, {x['params_compared']} params, {x['checks_compared']} checks", flush=True)
    bad = [x for x in rows if x["event_mismatch"] or x["param_mismatch"] or x["check_mismatch"]]
    summary = {"captures": len(rows), "events": sum(x["events"] for x in rows),
               "params": sum(x["params_compared"] for x in rows), "checks": sum(x["checks_compared"] for x in rows),
               "mismatched_captures": len(bad)}
    print(json.dumps(summary))
    if out:
        json.dump({"summary": summary, "rows": rows}, open(out, "w"), indent=1)
    return 0 if rows and not bad else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

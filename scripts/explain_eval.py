#!/usr/bin/env python3
"""Does `qgate explain` name the right fix? Runs it on every broken capture in tests/real/ whose fix we know (we made
the fixed capture, and the gate passes it), and grades the model's fix against that known fix.

Rules, set before the first run:
- the model sees what a reviewer in CI would have: the failing checks, the kernel events of the worst window, the
  thread roles, the command line the run used, and the program source with every comment removed (comments in the
  demo sources name the planted bugs). The fix is never in the prompt.
- third-party programs (rt-tests pi_stress, Eclipse Mosquitto): no source, only the command line.
- a fix counts as right if the model's `fix` (not its `cause`) matches the pattern for the known fix below; every
  answer is also saved whole in bench/explain/<case>.json for a person to read. A different fix that might also work
  counts as wrong: only the known fix has a passing re-trace behind it.
Limits: demo/qfaults.c and demo/rtdemo.c hold the broken and the fixed variant side by side behind a flag, so for
those cases the model has to work out from the trace which variant ran and point at the right code, not invent a fix
from nothing. The pi_stress and Mosquitto cases have no source at all.

Usage: QGATE_LLM_KEY=... python3 scripts/explain_eval.py [--only NAME]   (writes bench/explain/)
       python3 scripts/explain_eval.py --regrade   (grade the saved answers again, no model calls)
"""
import json
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
B = "examples/rtdemo-baseline.json"
# name, capture, config, baseline, sources, command line, known fix, pattern the model's fix must match
CASES = [
    ("rtdemo-nopi", "tests/real/tcg/nopi.txt.gz", "examples/rtdemo.toml", B, ["demo/rtdemo.c"], None,
     "create the shared mutex with PTHREAD_PRIO_INHERIT (the --no-pi run used PTHREAD_PRIO_NONE)",
     r"PRIO_INHERIT|priority inheritance|PRIO_PROTECT|priority ceiling"),
    ("rtdemo-via-server-nopi", "tests/real/tcg/via-server-nopi.txt.gz", "examples/rtdemo.toml", B, ["demo/rtdemo.c"],
     None, "the same: PTHREAD_PRIO_INHERIT on the mutex the store server takes",
     r"PRIO_INHERIT|priority inheritance|PRIO_PROTECT|priority ceiling"),
    ("deadlock-broken-09", "tests/real/faults/deadlock-broken-09.txt.gz", "examples/deadlock.toml", None,
     ["demo/qfaults.c"], "qfaults deadlock --nodes 6 --trip-ms 50 --seconds 1",
     "the last node reports back with MsgSendPulse() instead of MsgSend()", r"MsgSendPulse|\bpulse\b"),
    ("lockorder-broken-01", "tests/real/faults/lockorder-broken-01.txt.gz", "examples/lockorder.toml", None,
     ["demo/qfaults.c"], "qfaults lockorder --trip-ms 90 --seconds 1",
     "the flusher takes cfg before log, the same order as the writer",
     r"(same|consistent|fixed|global).{0,30}order|m_cfg.{0,80}(first|before)|cfg.{0,40}(first|before).{0,40}log"),
    ("mqueue-broken-02", "tests/real/faults/mqueue-broken-02.txt.gz", "examples/mqueue.toml", None,
     ["demo/qfaults.c"], "qfaults mqueue --seconds 2",
     "run the sensor (queue writer) at the reader's priority 60 instead of 10",
     r"(sensor|writer|mq_sensor_prio).{0,120}(60|reader'?s priority|ctrl'?s priority|above|higher|raise)"),
    ("irq-broken-04", "tests/real/faults/irq-broken-04.txt.gz", "examples/irq.toml", None, ["demo/qfaults.c"],
     "qfaults irq --handler-prio 10 --hog-prio 30 --hog-burst-us 3000 --hog-period-us 5000 --seconds 1",
     "run the interrupt handler thread above the load (40 or 60 instead of 10)",
     r"handler.{0,80}(prio|priority).{0,60}(3[1-9]|[4-9]\d|1\d\d|2[0-5]\d|above|higher|raise)"),
    ("pulse-broken-06", "tests/real/faults/pulse-broken-06.txt.gz", "examples/pulse.toml", None, ["demo/qfaults.c"],
     "qfaults pulse --period-us 1000 --work-us 1200 --seconds 1",
     "the consumer must need less time per pulse than the pulse period (work-us < period-us)",
     r"work.{0,60}(less|below|shorter|under|smaller|reduce)|period.{0,60}(longer|greater|above|increase|raise)|"
     r"--work-us\s*[1-9]\d{0,2}\b|--period-us\s*(1[3-9]\d\d|[2-9]\d\d\d)"),
    ("pistress-bad-01", "tests/real/thirdparty/pistress-bad-01.txt.gz", "examples/pi_stress.toml", None, [],
     "pi_stress --inversions=300 --groups=1  (rt-tests, built from source for QNX 8.0)",
     "put priority inheritance back on pi_stress's mutex (the bad build was patched to PTHREAD_PRIO_NONE)",
     r"PRIO_INHERIT|priority inheritance"),
    ("mosquitto-above-tcg-03", "tests/real/thirdparty/mosquitto-above-tcg-03.txt.gz", "examples/mosquitto.toml",
     None, [], "mosquitto broker at priority 10, mosquitto_sub -t ctl/speed at priority 30, mosquitto_pub -t ctl/speed"
     " at priority 25, bulk publisher and logger at 10; all MQTT over TCP on 127.0.0.1 (io-sock)",
     "start io-sock above the control clients (40 passes), or keep the control clients at or below io-sock's 21",
     r"io-sock.{0,120}(prio|priority)|(prio|priority).{0,80}io-sock|(at or )?below.{0,30}\b2[01]\b"),
]


def main(argv):
    only = argv[argv.index("--only") + 1] if "--only" in argv else None
    regrade = "--regrade" in argv
    os.chdir(ROOT)
    os.makedirs("bench/explain", exist_ok=True)
    rows = []
    for name, cap, cfg, base, srcs, cmd, known, pat in CASES:
        if only and name != only:
            continue
        out = f"bench/explain/{name}.json"
        if not regrade:
            args = [sys.executable, "-m", "qgate.cli", "explain", cap, "-c", cfg, "--platform", "qemu",
                    "--no-comments", "--json", out]
            if base:
                args += ["-b", base]
            for s in srcs:
                args += ["--source", s]
            if cmd:
                args += ["--context", cmd]
            if os.path.exists(out):
                os.unlink(out)
            r = subprocess.run(args, capture_output=True, text=True, timeout=900)
            if not os.path.exists(out) or r.returncode != 1:
                rows.append((name, "ERROR", known, (r.stderr or r.stdout).strip()[-300:]))
                print(f"{name}: ERROR rc={r.returncode} {r.stderr.strip()[-300:]}", flush=True)
                continue
        if not os.path.exists(out):
            rows.append((name, "ERROR", known, "no saved answer"))
            print(f"{name}: ERROR no saved answer", flush=True)
            continue
        with open(out) as fh:
            ans = json.load(fh)["answer"]
        ok = bool(re.search(pat, str(ans.get("fix", "")), re.I | re.S))
        rows.append((name, "RIGHT" if ok else "WRONG", known, ans))
        print(f"{name}: {'RIGHT' if ok else 'WRONG'}", flush=True)
    with open("bench/explain/eval.json" if not only else f"bench/explain/eval-{only}.json", "w") as fh:
        json.dump([{"case": n, "grade": g, "known_fix": k, "answer": a} for n, g, k, a in rows], fh, indent=1)
    right = sum(1 for r in rows if r[1] == "RIGHT")
    print(f"{right} of {len(rows)} fixes right")
    return 0 if right == len(rows) else 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

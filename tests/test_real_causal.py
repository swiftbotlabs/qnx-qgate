"""The newer checks and third-party code on REAL QNX 8.0 kernel traces, committed in tests/real/faults/ and
tests/real/thirdparty/ (captured with scripts/retrace.py from bench/scenarios/, QEMU x86_64, one CPU).

tests/real/MANIFEST lists each capture with its config, --platform and the exit code the gate must give
(1 for a broken build, 0 for a fixed one). The full set of 120 re-traced runs is summarised in
bench/retrace-results.json; these are one broken and one fixed capture per check, kept small.
A missing capture fails, never skips.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402

REAL = os.path.join(HERE, "real")


def manifest():
    rows = []
    with open(os.path.join(REAL, "MANIFEST")) as fh:
        for line in fh:
            line = line.strip()
            if line and not line.startswith("#"):
                path, cfg, plat, want = line.split()
                rows.append((os.path.join(ROOT, path), os.path.join(ROOT, cfg), plat, int(want)))
    return rows


def verdict(path, cfg, plat):
    checks, _ = gate.run_checks(parse_file(path), gate.load_config(cfg), None, plat)
    rc = 2 if any(c.status == "error" for c in checks) else 1 if any(c.status == "fail" for c in checks) else 0
    return rc, {c.name: c for c in checks}


def cap(sub, name):
    p = os.path.join(REAL, sub, name + ".txt.gz")
    if not os.path.isfile(p):
        raise AssertionError(f"missing capture {p}")
    return p


class ManifestTests(unittest.TestCase):
    def test_every_capture_gets_its_expected_verdict(self):
        rows = manifest()
        self.assertGreaterEqual(len(rows), 10)          # zero captures checked would prove nothing
        broken = fixed = 0
        for path, cfg, plat, want in rows:
            self.assertTrue(os.path.isfile(path), path)
            rc, _ = verdict(path, cfg, plat)
            self.assertEqual(rc, want, os.path.relpath(path, ROOT))
            broken += want == 1
            fixed += want == 0
        self.assertGreaterEqual(min(broken, fixed), 5)


class RealCausalTests(unittest.TestCase):
    def test_six_process_send_reply_ring_is_named(self):
        d, _ = A.send_reply_deadlock(parse_file(cap("faults", "deadlock-broken-09")))
        self.assertEqual(d["deadlocks"], 1)
        ring = d["cycle"].split(" -")
        self.assertEqual(len(ring), 7)                   # 6 hops back to the first node
        self.assertEqual(d["cycle"].count("-REPLY->"), 5)
        self.assertEqual(d["cycle"].count("-SEND->"), 1)
        self.assertGreater(d["longest_us"], 500_000)
        d, _ = A.send_reply_deadlock(parse_file(cap("faults", "deadlock-fixed-09")))
        self.assertEqual(d["deadlocks"], 0)
        self.assertGreater(d["messages"], 1000)          # thousands of healthy messages followed, none flagged

    def test_pi_stress_without_inheritance_reports_success_but_fails_the_gate(self):
        cfg = os.path.join(ROOT, "examples", "pi_stress.toml")
        bad = cap("thirdparty", "pistress-bad-01")
        rc, v = verdict(bad, cfg, "qemu")
        self.assertEqual(rc, 1)
        self.assertGreater(v["high priority inversion"].detail["windows"], 100)
        self.assertIn("high(3) -MUTEX-> low(1) READY while med(2) ran", v["high blocking chain inversion"].message)
        rc, _ = verdict(cap("thirdparty", "pistress-good-01"), cfg, "qemu")
        self.assertEqual(rc, 0)

    def test_cyclictest_latency_agrees_with_its_own_report(self):
        cfg = os.path.join(ROOT, "examples", "cyclictest.toml")
        _, good = verdict(cap("thirdparty", "cyclictest-good-01"), cfg, "qemu-icount")
        _, bad = verdict(cap("thirdparty", "cyclictest-bad-01"), cfg, "qemu-icount")
        g = good["timer interrupt -> cyclictest thread, max"]
        b = bad["timer interrupt -> cyclictest thread, max"]
        self.assertEqual((g.status, b.status), ("pass", "fail"))
        # cyclictest itself printed Max: 24 us (good) and Max: 2953 us (bad) for these two runs
        self.assertLess(g.value, 24)
        self.assertAlmostEqual(b.value, 2953, delta=100)


if __name__ == "__main__":
    unittest.main()

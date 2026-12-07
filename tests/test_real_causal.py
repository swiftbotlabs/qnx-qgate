"""The newer checks and third-party code on REAL QNX 8.0 kernel traces, committed in tests/real/faults/ and
tests/real/thirdparty/ (captured with scripts/retrace.py from bench/scenarios/, QEMU x86_64, one CPU).

tests/real/MANIFEST lists each capture with its config, --platform and the exit code the gate must give
(1 for a broken build, 0 for a fixed one or a clean workload, 2 when the trace cannot be judged). The full set of 120 re-traced runs is summarised in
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


class MutexLockOrder(unittest.TestCase):
    """demo/qfaults.c lockorder on QNX 8.0: two threads take two mutexes in opposite orders (AB-BA)."""

    CFG = os.path.join(ROOT, "examples", "lockorder.toml")

    def test_ab_ba_deadlock_found_from_the_mutex_owner_word(self):
        t = parse_file(cap("faults", "lockorder-broken-01"))
        d, _ = A.send_reply_deadlock(t)
        self.assertEqual(d["deadlocks"], 1)
        self.assertTrue(d["still_deadlocked_at_end"])
        self.assertRegex(d["cycle"], r"qfaults\[\d+\]/t2 -MUTEX-> qfaults\[\d+\]/t3 -MUTEX-> qfaults\[\d+\]/t2")
        self.assertGreater(d["owner_word_checked"], 10)          # the decode was checked on real unlocks ...
        self.assertEqual(d["owner_word_mismatches"], 0)          # ... and named the unlocking thread every time
        rc, _ = verdict(cap("faults", "lockorder-broken-01"), self.CFG, "qemu")
        self.assertEqual(rc, 1)

    def test_same_order_has_contention_but_no_deadlock(self):
        d, _ = A.send_reply_deadlock(parse_file(cap("faults", "lockorder-fixed-01")))
        self.assertEqual(d["deadlocks"], 0)
        self.assertGreater(d["mutex_waits"], 100)                # the threads did wait on each other's mutexes
        rc, _ = verdict(cap("faults", "lockorder-fixed-01"), self.CFG, "qemu")
        self.assertEqual(rc, 0)


class MessageQueueInversion(unittest.TestCase):
    """demo/qfaults.c mqueue on QNX 8.0: ctrl (60) waits in mq_receive() for a sensor thread; a hog (30) runs 3 ms in 5.
    broken: sensor at 10, so the hog keeps the writer off the CPU while ctrl waits; fixed: sensor at 60.
    The program cannot tell: both runs delivered every message and exited 0."""

    CFG = os.path.join(ROOT, "examples", "mqueue.toml")
    CTRL = A.ThreadSel(label="ctrl", proc="qfaults", tid=1, prio=60)

    def test_writer_kept_off_the_cpu_is_an_inversion_through_the_queue(self):
        d, _ = A.blocking_chain(parse_file(cap("faults", "mqueue-broken-02")), self.CTRL)
        self.assertGreater(d["mq_waits"], 1000)
        self.assertGreaterEqual(d["mq_waits_followed"], d["mq_waits"] - 1)   # all but the wait before the first send
        self.assertGreater(d["windows"], 100)
        self.assertRegex(d["longest_chain"], r"^qfaults/t1\(60\) -MQ-> qfaults/t2\(10\) READY while qfaults/t3\(30\) ran$")
        rc, _ = verdict(cap("faults", "mqueue-broken-02"), self.CFG, "qemu")
        self.assertEqual(rc, 1)

    def test_writer_at_the_readers_priority_passes(self):
        d, _ = A.blocking_chain(parse_file(cap("faults", "mqueue-fixed-04")), self.CTRL)
        self.assertGreater(d["mq_waits_followed"], 1000)
        self.assertEqual(d["windows"], 0)
        rc, _ = verdict(cap("faults", "mqueue-fixed-04"), self.CFG, "qemu")
        self.assertEqual(rc, 0)


class UnmodifiedWorkload(unittest.TestCase):
    """rt-tests pmqtest + hackbench, unmodified, no planted bug (bench/scenarios/pmqtest-hackbench.txt).

    hackbench's 20 threads read and write pipes through QNX's `pipe` resource manager: most of their thousands of
    REPLY-blocked waits are deferred replies (every pipe thread back in MsgReceive while the reader still waits).
    A rule that counts a server waiting in MsgReceive as stuck reports a deadlock here; qgate must not."""

    CFG = os.path.join(ROOT, "examples", "pmqtest-hackbench.toml")

    def test_whole_system_deadlock_check_examines_the_workload_and_stays_quiet(self):
        t = parse_file(cap("thirdparty", "pmqhb-tcg-01"))
        self.assertIn("hackbench", t.proc_names.values())
        self.assertIn("pmqtest", t.proc_names.values())
        d, wins = A.send_reply_deadlock(t)
        self.assertEqual((d["deadlocks"], wins), (0, []))
        self.assertGreater(d["messages"], 10000)       # the check walked the real traffic, it did not see nothing
        rc, v = verdict(cap("thirdparty", "pmqhb-tcg-01"), self.CFG, "qemu")
        self.assertEqual(rc, 0)
        self.assertEqual(v["no Send/Reply deadlock"].status, "pass")
        self.assertEqual(v["pmqtest receiver #0 wake-up latency p99"].status, "info")   # wall-clock under plain QEMU

    def test_trace_that_missed_the_workload_is_never_a_pass(self):
        rc, v = verdict(cap("thirdparty", "pmqhb-icount-04"), self.CFG, "qemu-icount")
        self.assertEqual(rc, 2)
        self.assertEqual(v["pmqtest receiver #0 wake-up latency p99"].status, "error")


if __name__ == "__main__":
    unittest.main()

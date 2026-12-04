"""Checks against REAL QNX 8.0 kernel traces of demo/rtdemo.c (QEMU x86_64, one CPU), committed in tests/real/.

Captured with scripts/capture.sh (tracelogger -w, printed with the SDP's traceprinter), gzip'd, unmodified.
tests/real/tcg/     plain QEMU TCG (guest clock follows the host)
tests/real/icount/  QEMU -icount shift=0,sleep=off,align=off (guest clock follows the instruction count)
Each holds good-1..5 (default build), nopi (--no-pi), slow (--msg-work-us 150), via-server (--via-server) and
via-server-nopi (--via-server --no-pi). tests/real/video/ holds the two runs shown in the demo video (2026-11-28,
the rtdemo of that day, before --via-server existed). See tests/real/README.md.

These tests run by default. A missing capture is a failure, never a skip: zero traces checked proves nothing.
QGATE_REAL_TRACES=DIR points them at your own captures with the same layout.
"""
import glob
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402

D = os.environ.get("QGATE_REAL_TRACES") or os.path.join(HERE, "real")
CFG_PATH = os.path.join(ROOT, "examples", "rtdemo.toml")
MODES = {  # capture mode -> (baseline file, --platform)
    "tcg": (os.path.join(ROOT, "examples", "rtdemo-baseline.json"), "qemu"),
    "icount": (os.path.join(ROOT, "examples", "rtdemo-icount-baseline.json"), "qemu-icount"),
}
INV, CHAIN, IPC = "ctrl priority inversion", "ctrl blocking chain inversion", "client MsgSend round trip p50"
WAKE, MISS = "ctrl wake-up latency p99", "ctrl deadline misses (500 us)"


def fx(mode, name):
    return sorted(glob.glob(os.path.join(D, mode, name + ".txt*")))


class RealTraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import json
        cls.cfg = gate.load_config(CFG_PATH)
        cls.base = {}
        for mode, (bpath, _) in MODES.items():
            with open(bpath) as fh:
                cls.base[mode] = json.load(fh)
        cls._cache = {}

    def run_gate(self, path, mode):
        key = (path, mode)
        if key not in self._cache:
            self._cache[key] = gate.run_checks(parse_file(path), self.cfg, self.base[mode], MODES[mode][1])[0]
        return {c.name: c for c in self._cache[key]}

    def test_fixture_set_is_complete(self):
        for mode in MODES:
            self.assertEqual(len(fx(mode, "good-*")), 5, (D, mode))
            for name in ("nopi", "slow", "via-server", "via-server-nopi"):
                self.assertEqual(len(fx(mode, name)), 1, (D, mode, name))
        self.assertEqual(len(fx("video", "good")) + len(fx("video", "nopi")), 2, D)

    def test_baselines_are_the_median_of_the_committed_good_runs(self):
        for mode in MODES:
            runs = [gate.baseline_from(gate.run_checks(parse_file(f), self.cfg)[0]) for f in fx(mode, "good-*")]
            self.assertEqual(len(runs), 5)
            want = gate.merge_baselines(runs)
            self.assertEqual(set(want), set(self.base[mode]), mode)
            for k, v in want.items():
                self.assertAlmostEqual(self.base[mode][k], v, places=6, msg=(mode, k))

    def test_good_runs_pass(self):
        for mode in MODES:
            for f in fx(mode, "good-*") + fx(mode, "via-server"):
                bad = {k: c.message for k, c in self.run_gate(f, mode).items() if c.status in ("fail", "error")}
                self.assertEqual(bad, {}, f)

    def test_missing_priority_inheritance_fails_on_inversion_only(self):
        for mode in MODES:
            (f,) = fx(mode, "nopi")
            v = self.run_gate(f, mode)
            failed = {k for k, c in v.items() if c.status in ("fail", "error")}
            self.assertIn(CHAIN, failed, f)
            self.assertLessEqual(failed, {INV, CHAIN}, f)  # the failure is for the right reason
            self.assertIn("ctrl(50) -MUTEX-> logger(10) READY while", v[CHAIN].message)
        # Under plain TCG the telemetry thread collides with the lock, so the mutex-only check fails too. Under
        # -icount the schedule's phase is fixed and telem never collides; only the chain check, which reads every
        # thread's priority from the trace, sees system threads (prio 21) running while ctrl waits on the logger.
        (f,) = fx("tcg", "nopi")
        self.assertEqual(self.run_gate(f, "tcg")[INV].status, "fail")

    def test_video_runs(self):
        (good,), (bad,) = fx("video", "good"), fx("video", "nopi")
        self.assertEqual({c.status for c in self.run_gate(good, "tcg").values()} - {"pass", "info"}, set())
        v = self.run_gate(bad, "tcg")
        self.assertEqual(v[INV].status, "fail")
        self.assertEqual(v[INV].value, 7748.1)  # the number shown in the video
        self.assertEqual(v[INV].detail["windows"], 85)

    def test_slow_server_fails_on_msgsend_only(self):
        for mode in MODES:
            (f,) = fx(mode, "slow")
            v = self.run_gate(f, mode)
            self.assertEqual(v[IPC].status, "fail", f)
            self.assertEqual((v[INV].status, v[CHAIN].status), ("pass", "pass"), f)

    def test_inversion_behind_a_server_needs_the_chain_check(self):
        for mode in MODES:
            (f,) = fx(mode, "via-server-nopi")
            v = self.run_gate(f, mode)
            self.assertEqual(v[INV].status, "pass", f)  # ctrl never blocks on the mutex itself
            self.assertEqual(v[CHAIN].status, "fail", f)
            self.assertIn("ctrl(50) -REPLY-> store(50) -MUTEX-> logger(10) READY while", v[CHAIN].message)

    def test_wall_clock_checks_enforced_only_with_icount(self):
        for f in fx("tcg", "good-*"):
            v = self.run_gate(f, "tcg")
            self.assertEqual((v[WAKE].status, v[MISS].status), ("info", "info"), f)
        for f in fx("icount", "good-*"):
            v = self.run_gate(f, "icount")
            self.assertEqual((v[WAKE].status, v[MISS].status), ("pass", "pass"), f)

    def test_icount_makes_msgsend_timing_repeatable(self):
        def spread(mode):
            xs = [self.run_gate(f, mode)[IPC].value for f in fx(mode, "good-*")]
            return max(xs) / min(xs)
        self.assertLess(spread("icount"), 1.01)
        self.assertLess(spread("icount"), spread("tcg"))


class PositiveControl(unittest.TestCase):
    """The gate, not the test, catches the bug: with the inversion checks removed from the config the bad capture
    PASSES (exit 0); with them in, the same capture FAILS (exit 1)."""

    def cli(self, trace, cfg):
        return subprocess.run([sys.executable, "-m", "qgate.cli", "check", trace, "-c", cfg, "-b", MODES["tcg"][0],
                               "--platform", "qemu"], cwd=ROOT, capture_output=True, text=True)

    def test_guard_off_passes_guard_on_fails(self):
        (bad,) = fx("tcg", "nopi")
        with open(CFG_PATH) as fh:
            blocks = fh.read().split("[[check]]")
        off = "[[check]]".join(b for b in blocks if 'kind = "inversion"' not in b and 'kind = "blocking_chain"' not in b)
        self.assertEqual(len(blocks) - len(off.split("[[check]]")), 2)  # exactly the two inversion checks removed
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as fh:
            fh.write(off)
        try:
            r = self.cli(bad, fh.name)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        finally:
            os.unlink(fh.name)
        r = self.cli(bad, CFG_PATH)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("FAIL  ctrl priority inversion", r.stdout)


if __name__ == "__main__":
    unittest.main()

"""Checks against REAL QNX 8.0 traces captured with scripts/capture.sh (QEMU x86_64, TCG).

The traces are not committed (they are produced with each user's own QNX SDP licence), so these tests
skip unless QGATE_REAL_TRACES points at a directory holding pi*.txt, nopi*.txt and slowipc*.txt.
"""
import glob
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402

D = os.environ.get("QGATE_REAL_TRACES", "")
CFG = os.path.join(ROOT, "examples", "rtdemo.toml")


def files(prefix):
    return sorted(glob.glob(os.path.join(D, prefix + "*.txt"))) if D else []


@unittest.skipUnless(files("pi") and files("nopi") and files("slowipc"), "no real traces (set QGATE_REAL_TRACES)")
class RealTraceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.cfg = gate.load_config(CFG)
        runs = [gate.baseline_from(gate.run_checks(parse_file(f), cls.cfg)[0]) for f in files("pi")]
        cls.base = gate.merge_baselines(runs)

    def verdicts(self, path):
        checks, _ = gate.run_checks(parse_file(path), self.cfg, self.base, "qemu")
        return {c.name: c.status for c in checks}

    def test_good_runs_pass(self):
        for f in files("pi"):
            v = self.verdicts(f)
            self.assertNotIn("fail", v.values(), (f, v))
            self.assertNotIn("error", v.values(), (f, v))

    def test_missing_priority_inheritance_fails_on_inversion(self):
        for f in files("nopi"):
            self.assertEqual(self.verdicts(f)["ctrl priority inversion"], "fail", f)

    def test_slow_server_fails_on_msgsend(self):
        for f in files("slowipc"):
            self.assertEqual(self.verdicts(f)["client MsgSend round trip p50"], "fail", f)


if __name__ == "__main__":
    unittest.main()

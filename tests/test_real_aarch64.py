"""The same checks on REAL QNX 8.0 aarch64le kernel traces, committed in tests/real/aarch64le/.

Our own programs (demo/rtdemo.c, demo/qfaults.c) built with qcc -Vgcc_ntoaarch64le, a QNX 8.0 aarch64le image made by
mkqnximage --arch=aarch64le, booted on QEMU's emulated 'virt' machine (GICv3, Cortex-A57, TCG, one CPU), traced with
tracelogger -w and printed with traceprinter. Emulated hardware, not a board. tests/real/MANIFEST holds each file's
expected exit code (tests/test_real_causal.py); this file checks what is behind those verdicts.
A missing capture fails, never skips.
"""
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402

REAL = os.path.join(HERE, "real", "aarch64le")
RTDEMO = os.path.join(ROOT, "examples", "rtdemo.toml")
INV, CHAIN = "ctrl priority inversion", "ctrl blocking chain inversion"
NAMES = ["good-1", "good-2", "good-3", "nopi-1", "nopi-2", "nopi-3", "via-server-good-06", "via-server-nopi-06",
         "deadlock-broken-09", "deadlock-fixed-09"]


def cap(name):
    p = os.path.join(REAL, name + ".txt.gz")
    if not os.path.isfile(p):
        raise AssertionError(f"missing capture {p}")
    return p


def checks(name, cfg=RTDEMO):
    cs, _ = gate.run_checks(parse_file(cap(name)), gate.load_config(cfg), None, "qemu")
    return {c.name: c for c in cs}


class Aarch64Captures(unittest.TestCase):
    def test_every_capture_is_qnx8_on_the_qemu_virt_machine(self):
        for n in NAMES:
            h = parse_file(cap(n)).header
            self.assertEqual(h.get("TRACE_MACHINE"), "QEMU_virt", n)     # aarch64 'virt', not the x86 PC machine
            self.assertEqual(h.get("TRACE_SYS_RELEASE"), "8.0.0", n)
            self.assertEqual(h.get("TRACE_CPU_NUM"), "1", n)

    def test_missing_priority_inheritance_fails_both_inversion_checks(self):
        for n in ("nopi-1", "nopi-2", "nopi-3"):
            c = checks(n)
            self.assertEqual((c[INV].status, c[CHAIN].status), ("fail", "fail"), n)
            self.assertIn("ctrl(50) -MUTEX-> logger(10)", c[CHAIN].message, n)
        for n in ("good-1", "good-2", "good-3", "via-server-good-06"):
            c = checks(n)
            self.assertEqual((c[INV].status, c[CHAIN].status), ("pass", "pass"), n)
            self.assertFalse([k for k, v in c.items() if v.status in ("fail", "error")], n)

    def test_inversion_behind_a_server_needs_the_chain_check(self):
        c = checks("via-server-nopi-06")
        self.assertEqual(c[INV].status, "pass")          # the mutex-only check cannot see it
        self.assertEqual(c[CHAIN].status, "fail")
        self.assertIn("ctrl(50) -REPLY-> store(50) -MUTEX-> logger(10)", c[CHAIN].message)

    def test_six_process_send_reply_ring_is_named(self):
        d, _ = A.send_reply_deadlock(parse_file(cap("deadlock-broken-09")))
        self.assertEqual(d["deadlocks"], 1)
        self.assertEqual(len(d["cycle"].split(" -")), 7)  # 6 hops back to the first node
        self.assertEqual(d["cycle"].count("-REPLY->"), 5)
        self.assertEqual(d["cycle"].count("-SEND->"), 1)
        d, _ = A.send_reply_deadlock(parse_file(cap("deadlock-fixed-09")))
        self.assertEqual(d["deadlocks"], 0)
        self.assertGreater(d["messages"], 1000)

    def test_positive_control_guard_off_passes_guard_on_fails(self):
        """With the two inversion checks removed the aarch64 --no-pi capture passes; with them in it fails."""
        with open(RTDEMO) as fh:
            blocks = fh.read().split("[[check]]")
        off = "[[check]]".join(b for b in blocks if 'kind = "inversion"' not in b and 'kind = "blocking_chain"' not in b)
        self.assertEqual(len(blocks) - len(off.split("[[check]]")), 2)
        with tempfile.NamedTemporaryFile("w", suffix=".toml", delete=False) as fh:
            fh.write(off)

        def cli(cfg):
            return subprocess.run([sys.executable, "-m", "qgate.cli", "check", cap("nopi-1"), "-c", cfg,
                                   "--platform", "qemu"], cwd=ROOT, capture_output=True, text=True)
        try:
            r = cli(fh.name)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        finally:
            os.unlink(fh.name)
        r = cli(RTDEMO)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()

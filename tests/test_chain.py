"""blocking_chain: priority inversion that hides behind a server (synthetic traces in the QNX 8.0 layout),
plus trace-file handling (.gz / .xz / binary .kev sniffing, decompression cap)."""
import gzip
import lzma
import os
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from gen_fixture import gen_chain  # noqa: E402
from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from qgate.trace import parse_file, parse_lines, sniff  # noqa: E402

CTRL = A.ThreadSel("ctrl", proc="rtdemo", tid=2, prio=50)
CFG = {
    "thread": [{"label": "ctrl", "proc": "rtdemo", "tid": 2, "prio": 50},
               {"label": "logger", "proc": "rtdemo", "tid": 3, "prio": 10, "holder": True},
               {"label": "telem", "proc": "rtdemo", "tid": 4, "prio": 30},
               {"label": "store", "proc": "rtdemo", "tid": 7}],
    "check": [{"name": "mutex inversion", "kind": "inversion", "victim": "ctrl", "max_total_us": 0},
              {"name": "chain inversion", "kind": "blocking_chain", "victim": "ctrl", "max_total_us": 0}],
}


def trace(**kw):
    return parse_lines(gen_chain(**kw).splitlines(True))


class ChainTests(unittest.TestCase):
    def test_priority_inheritance_through_server_passes(self):
        d, wins = A.blocking_chain(trace(no_pi=False), CTRL)
        self.assertEqual((d["windows"], d["total_us"]), (0, 0))
        self.assertGreater(d["victim_blocked_us"], 0)   # ctrl did block: the check had something to look at
        self.assertEqual(d["mutex_holders_found"], 10)  # every mutex wait resolved to its holder
        self.assertEqual(wins, [])

    def test_inversion_behind_server_is_caught(self):
        d, wins = A.blocking_chain(trace(no_pi=True), CTRL)
        self.assertEqual(d["windows"], 10)
        self.assertAlmostEqual(d["total_us"], 6000.0, places=0)
        self.assertEqual(d["via_server_windows"], 10)
        self.assertIn("-REPLY->", d["longest_chain"])
        self.assertIn("-MUTEX->", d["longest_chain"])
        self.assertTrue(d["longest_chain"].endswith("READY while rtdemo/t4(30) ran"), d["longest_chain"])

    def test_mutex_only_check_is_blind_to_it_and_gate_reports_why(self):
        checks, spans = gate.run_checks(trace(no_pi=True), CFG)
        v = {c.name: c for c in checks}
        self.assertEqual(v["mutex inversion"].status, "pass")  # ctrl is REPLY-blocked, never MUTEX-blocked
        self.assertEqual(v["chain inversion"].status, "fail")
        self.assertIn("ctrl(50) -REPLY-> store(50) -MUTEX-> logger(10) READY while telem(30) ran",
                      v["chain inversion"].message)
        self.assertEqual(len(spans["chain inversion"]), 10)

    def test_unknown_holder_is_not_guessed(self):
        # Without the SyncMutexUnlock kernel call the holder cannot be proven: no edge, no window.
        d, _ = A.blocking_chain(trace(no_pi=True, unlock_call=False), CTRL)
        self.assertEqual(d["mutex_holders_found"], 0)
        self.assertEqual(d["windows"], 0)

    def test_missing_victim_is_an_error(self):
        cfg = {"thread": [{"label": "x", "proc": "absent", "tid": 2}],
               "check": [{"kind": "blocking_chain", "victim": "x", "max_total_us": 0}]}
        checks, _ = gate.run_checks(trace(), cfg)
        self.assertEqual(checks[0].status, "error")


class FileTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.TemporaryDirectory()
        self.text = gen_chain(no_pi=True)

    def tearDown(self):
        self.d.cleanup()

    def path(self, name, data, mode="wb"):
        p = os.path.join(self.d.name, name)
        with open(p, mode) as fh:
            fh.write(data)
        return p

    def test_compressed_traces_by_content_not_name(self):
        raw = self.text.encode()
        for name, data, kind in (("a.txt", raw, "text"), ("b.bin", gzip.compress(raw), "gzip"),
                                 ("c.txt", lzma.compress(raw), "xz")):
            p = self.path(name, data)
            self.assertEqual(sniff(p), kind)
            self.assertEqual(len(parse_file(p).events), len(parse_lines(self.text.splitlines(True)).events))

    def test_decompression_cap(self):
        p = self.path("big.gz", gzip.compress(self.text.encode()))
        with self.assertRaises(ValueError):
            parse_file(p, max_bytes=1000)

    def test_kev_decoder_and_traceprinter_route(self):
        p = self.path("t.kev", b"TRACE_HEADER_BEGIN::TRACE_DATE::x\x00\x01\x02")
        self.assertEqual(sniff(p), "kev")
        old = os.environ.get("PATH"), os.environ.pop("QGATE_TRACEPRINTER", None)
        os.environ["PATH"] = self.d.name  # no traceprinter here
        try:
            with self.assertRaisesRegex(ValueError, "not a QNX .kev trace"):  # own decoder, fails closed
                parse_file(p)
            os.environ["QGATE_TRACEPRINTER"] = "path"
            with self.assertRaisesRegex(ValueError, "traceprinter"):
                parse_file(p)
            os.environ["QGATE_TRACEPRINTER"] = "/bin/false"
            with self.assertRaisesRegex(ValueError, "traceprinter failed"):
                parse_file(p)
        finally:
            os.environ["PATH"] = old[0]
            os.environ.pop("QGATE_TRACEPRINTER", None)
            if old[1] is not None:
                os.environ["QGATE_TRACEPRINTER"] = old[1]

    def test_other_binary_is_refused(self):
        p = self.path("x.bin", b"\x00\x01\x02" * 50)
        with self.assertRaises(ValueError):
            sniff(p)


if __name__ == "__main__":
    unittest.main()

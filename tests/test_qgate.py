import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

from gen_fixture import gen  # noqa: E402
from qgate import gate, report  # noqa: E402
from qgate.trace import parse_lines  # noqa: E402

CFG = gate.load_config(os.path.join(ROOT, "examples", "qgate.toml"))


def run(text, base=None):
    tr = parse_lines(text.splitlines(True))
    return tr, *gate.run_checks(tr, CFG, base)


def by_name(checks):
    return {c.name: c for c in checks}


class ParserTests(unittest.TestCase):
    def test_doc_example_lines(self):
        # Lines copied from the traceprinter example in the QNX docs.
        txt = """TRACE_CYCLES_PER_SEC:: 400181900
t:0x1310da15 CPU:01 CONTROL :TIME msb:0x0000000f, lsb(offset):0x1310d81c
t:0x1310e89d CPU:01 PROCESS :PROCCREATE_NAME
 ppid:0
 pid:1
 name:./procnto-smp-instr
t:0x1310eee4 CPU:00 THREAD :THCREATE pid:1 tid:1
t:0x1310f052 CPU:00 THREAD :THRUNNING pid:1 tid:1
"""
        tr = parse_lines(txt.splitlines(True))
        self.assertEqual(len(tr.events), 4)
        self.assertEqual(tr.events[0].cycles >> 32, 0xF)
        self.assertEqual(tr.proc_names[1], "procnto-smp-instr")
        self.assertEqual(tr.events[3].pid_tid(), (1, 1))
        self.assertEqual(tr.warnings, [])

    def test_lsb_rollover(self):
        tr = parse_lines(gen(False).splitlines(True))
        cyc = [e.cycles for e in tr.events]
        self.assertEqual(cyc, sorted(cyc))
        self.assertGreater(tr.us(cyc[-1] - cyc[0]), 290_000)  # ~300 ms, crosses 2^32 cycles

    def test_missing_rate_is_an_error(self):
        with self.assertRaises(ValueError):
            parse_lines(["t:0x1 CPU:00 THREAD :THRUNNING pid:1 tid:1\n"])


class GateTests(unittest.TestCase):
    def setUp(self):
        _, checks, _ = run(gen(False))
        self.base = gate.baseline_from(checks)

    def test_good_passes(self):
        _, checks, _ = run(gen(False, seed=11), self.base)
        self.assertTrue(all(c.status == "pass" for c in checks), [c.message for c in checks])

    def test_no_priority_inheritance_is_caught(self):
        _, checks, spans = run(gen(True), self.base)
        c = by_name(checks)
        self.assertEqual(c["ctrl priority inversion"].status, "fail")
        self.assertEqual(c["ctrl deadline misses"].status, "fail")
        self.assertEqual(c["ctrl deadline misses"].value, 30)
        self.assertEqual(len(spans["ctrl priority inversion"]), 30)

    def test_ipc_regression_is_caught(self):
        _, checks, _ = run(gen(False, sendlat=60), self.base)
        c = by_name(checks)
        self.assertEqual(c["client MsgSend round trip p99"].status, "fail")
        self.assertEqual(c["ctrl priority inversion"].status, "pass")

    def test_unknown_thread_is_error_not_pass(self):
        cfg = {"check": [{"kind": "sched_latency", "thread": "nope"}]}
        tr = parse_lines(gen(False).splitlines(True))
        checks, _ = gate.run_checks(tr, cfg)
        self.assertEqual(checks[0].status, "error")

    def test_absent_metric_is_error(self):
        cfg = {"thread": [{"label": "x", "proc": "absent"}],
               "check": [{"kind": "sched_latency", "thread": "x", "max_us": 1}]}
        tr = parse_lines(gen(False).splitlines(True))
        checks, _ = gate.run_checks(tr, cfg)
        self.assertEqual(checks[0].status, "error")


class OutputTests(unittest.TestCase):
    def test_junit_and_html(self):
        tr, checks, spans = run(gen(True))
        x = report.junit(checks)
        self.assertIn('failures="2"', x)
        h = report.html_report(tr, checks, spans)
        self.assertIn("FAIL", h)
        self.assertNotIn("<script", h)

    def test_cli_exit_codes(self):
        with tempfile.TemporaryDirectory() as d:
            for name, kw, rc in (("good", {}, 0), ("bad", {"no_pi": True}, 1)):
                p = os.path.join(d, name + ".txt")
                with open(p, "w") as fh:
                    fh.write(gen(**kw))
                r = subprocess.run([sys.executable, "-m", "qgate.cli", "check", p, "-c",
                                    os.path.join(ROOT, "examples", "qgate.toml"),
                                    "--junit", os.path.join(d, "j.xml")], cwd=ROOT, capture_output=True)
                self.assertEqual(r.returncode, rc, r.stdout + r.stderr)
            r = subprocess.run([sys.executable, "-m", "qgate.cli", "summary", os.path.join(d, "nope.txt")],
                               cwd=ROOT, capture_output=True)
            self.assertEqual(r.returncode, 2)


if __name__ == "__main__":
    unittest.main()

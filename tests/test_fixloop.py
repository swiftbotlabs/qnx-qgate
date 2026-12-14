"""The patch loop's offline parts: the wait-for graph read from real QNX 8.0 captures, the model's edits applied fail
closed, the command-line guard, the broken-only sources, and the program-output check. No SDP, no model calls."""
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "scripts"))
from qgate import explain, gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402
import fix_loop  # noqa: E402


def graph(cap, cfg, base=None):
    import json
    import re
    tr = parse_file(os.path.join(ROOT, cap))
    c = gate.load_config(os.path.join(ROOT, cfg))
    b = json.load(open(os.path.join(ROOT, base))) if base else None
    checks, spans = gate.run_checks(tr, c, b, "qemu")
    labels = {sel.resolve(tr): sel.label for sel in gate._threads(c).values() if sel.resolve(tr)}
    f = [x for x in checks if x.status == "fail"][0]
    w = max(spans[f.name], key=lambda s: s[1] - s[0])
    pids = {k[0] for k in labels} | {int(x) for x in re.findall(r"\[(\d+)\]", f.message)}
    return explain.wait_for_graph(tr, (w[0] + w[1]) / 2, labels, pids or None)


class WaitForGraph(unittest.TestCase):
    def test_lock_order_ring_names_two_mutexes(self):
        g = "\n".join(graph("tests/real/faults/lockorder-broken-01.txt.gz", "examples/lockorder.toml"))
        self.assertRegex(g, r"qfaults/t2 \(prio \d+\) waits for mutex (M\d), held by qfaults/t3")
        self.assertRegex(g, r"qfaults/t3 \(prio \d+\) waits for mutex (M\d), held by qfaults/t2")
        a = __import__("re").findall(r"waits for mutex (M\d)", g)
        self.assertEqual(len(set(a)), 2)                   # two different mutexes: the AB-BA ring
        self.assertNotIn("io-sock", g)                     # system processes are left out

    def test_inversion_shows_owner_ready_and_middle_thread_running(self):
        g = graph("tests/real/tcg/nopi.txt.gz", "examples/rtdemo.toml", "examples/rtdemo-baseline.json")
        self.assertIn("running: telem (prio 30)", g)
        self.assertTrue(any(x.startswith("ctrl (prio 50) waits for mutex") and "held by logger (prio 10) which is "
                            "READY" in x for x in g))

    def test_send_reply_cycle_names_each_process(self):
        g = graph("tests/real/faults/deadlock-broken-09.txt.gz", "examples/deadlock.toml")
        self.assertEqual(sum("REPLY-blocked on a message to qfaults[" in x for x in g), 5)
        self.assertEqual(sum("SEND-blocked on a message to qfaults[" in x for x in g), 1)

    def test_no_time_values(self):
        for x in graph("tests/real/tcg/via-server-nopi.txt.gz", "examples/rtdemo.toml", "examples/rtdemo-baseline.json"):
            self.assertNotRegex(x, r"\d\s?(us|µs|ms|ns)\b")


class Edits(unittest.TestCase):
    SRC = {"a.c": "int x = 1;\nint y = 1;\n"}

    def test_applies_exact_unique_text(self):
        out = explain.apply_edits(self.SRC, [{"file": "a.c", "find": "int y = 1;", "replace": "int y = 2;"}])
        self.assertEqual(out["a.c"], "int x = 1;\nint y = 2;\n")

    def test_fails_closed(self):
        for bad in ([{"file": "a.c", "find": "= 1;", "replace": ""}],          # twice
                    [{"file": "a.c", "find": "int z", "replace": ""}],         # absent
                    [{"file": "b.c", "find": "int x", "replace": ""}],         # unknown file
                    [{"file": "a.c", "find": "", "replace": "x"}],             # empty find
                    {"file": "a.c"}):                                          # not a list
            with self.assertRaises(ValueError):
                explain.apply_edits(self.SRC, bad)
        self.assertEqual(self.SRC["a.c"], "int x = 1;\nint y = 1;\n")         # nothing half-applied


class Guards(unittest.TestCase):
    def test_command_line_same_program_and_subcommand(self):
        old = "@trace=4 qfaults mqueue --seconds 2"
        self.assertEqual(fix_loop.check_run(None, old), old)
        self.assertEqual(fix_loop.check_run("/data/opt/qfaults mqueue --seconds 2 --x 1", old),
                         "@trace=4 qfaults mqueue --seconds 2 --x 1")
        self.assertEqual(fix_loop.check_run("qfaults mqueue", old), "@trace=4 qfaults mqueue --seconds 2")
        for bad in ("qfaults pulse --seconds 2", "rtdemo --seconds 2", "qfaults mqueue --seconds 2;reboot",
                    "qfaults mqueue $(id)"):
            with self.assertRaises(ValueError):
                fix_loop.check_run(bad, old)

    def test_output_check(self):
        self.assertTrue(fix_loop.output_ok("qfaults: pulse sent=9 handled=9\n[exit 0]\n", ["sent", "handled"])[0])
        self.assertFalse(fix_loop.output_ok("qfaults: pulse sent=9 handled=0\n[exit 0]\n", ["handled"])[0])
        self.assertFalse(fix_loop.output_ok("qfaults: pulse sent=9 handled=9\n[exit 1]\n", ["handled"])[0])
        self.assertFalse(fix_loop.output_ok("qfaults: pulse sent=9\n[exit 0]\n", ["handled"])[0])
        self.assertFalse(fix_loop.output_ok("no exit line", [])[0])

    def test_program_line_has_no_measured_times(self):
        self.assertNotIn("=29", fix_loop.redact_program_line("rtdemo: cycles=1006 deadline_misses(>500us)=29"))
        self.assertNotIn("4512", fix_loop.redact_program_line("qfaults: mqueue sent=9 worst_gap_us=4512"))
        self.assertIn("cycles=1006", fix_loop.redact_program_line("rtdemo: cycles=1006 deadline_misses(>500us)=29"))

    def test_broken_only_sources_hold_no_fixed_variant_or_comments(self):
        for name, src, edits, *_ in fix_loop.CASES:
            s = fix_loop.broken_only(src, edits)
            self.assertNotIn("/*", s)
            if name.startswith("rtdemo"):
                self.assertNotIn("PTHREAD_PRIO_INHERIT", s)
            self.assertNotRegex(s, r"fixed|no_pi|no-pi")
            if name == "deadlock":
                self.assertNotIn("MsgSendPulse(first", s)
            if name == "lockorder":
                self.assertNotIn("!lo_fixed", s)
            if name == "mqueue":
                self.assertNotIn("? 60 : 10", s)

    def test_reference_fixes_apply_to_the_broken_only_sources(self):
        for name, src, edits, *_ in fix_loop.CASES:
            ed, run = fix_loop.REFERENCE[name]
            base = os.path.basename(src)
            s = fix_loop.broken_only(src, edits)
            out = explain.apply_edits({base: s}, [{"file": base, "find": f, "replace": r} for f, r in ed])[base]
            self.assertTrue(out != s or run)


if __name__ == "__main__":
    unittest.main()

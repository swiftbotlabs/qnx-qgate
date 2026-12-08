"""`qgate explain` builds its prompt offline: it never sends anything without QGATE_LLM_KEY, it leaves time values out
(QNX licence 4.6(i)), it strips comments when asked, and a passing trace has nothing to explain."""
import contextlib
import io
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
from qgate import cli, explain  # noqa: E402


def run(*args):
    out = io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
        rc = cli.main(list(args))
    return rc, out.getvalue()


class Explain(unittest.TestCase):
    def setUp(self):
        os.chdir(ROOT)

    def test_prompt_has_chain_events_no_times(self):
        rc, out = run("explain", "tests/real/tcg/via-server-nopi.txt.gz", "-c", "examples/rtdemo.toml",
                      "-b", "examples/rtdemo-baseline.json", "--platform", "qemu", "--source", "demo/rtdemo.c",
                      "--no-comments", "--prompt-only")
        self.assertEqual(rc, 1)
        self.assertIn("ctrl(50) -REPLY-> store(50) -MUTEX-> logger(10)", out)
        self.assertIn("store calls SYNC_MUTEX_LOCK", out)
        self.assertIn("PTHREAD_PRIO_INHERIT", out)          # the code is there...
        self.assertNotIn("unbounded priority inversion", out)  # ...the comment naming the bug is not
        for line in out.splitlines():
            if "blocking chain inversion" in line:
                self.assertNotRegex(line, r"[1-9][0-9.,]* ?(us|µs|ms)\b")

    def test_passing_trace_needs_no_model(self):
        rc, out = run("explain", "tests/real/tcg/via-server.txt.gz", "-c", "examples/rtdemo.toml",
                      "-b", "examples/rtdemo-baseline.json", "--platform", "qemu")
        self.assertEqual(rc, 0)
        self.assertIn("nothing to explain", out)

    def test_no_key_no_request(self):
        old = os.environ.pop("QGATE_LLM_KEY", None)
        try:
            with self.assertRaises(ValueError):
                explain.ask("x")
        finally:
            if old is not None:
                os.environ["QGATE_LLM_KEY"] = old

    def test_no_times_html_report(self):
        import re
        import tempfile
        fd, path = tempfile.mkstemp(suffix=".html")
        os.close(fd)
        try:
            rc, out = run("check", "tests/real/tcg/nopi.txt.gz", "-c", "examples/rtdemo.toml",
                          "-b", "examples/rtdemo-baseline.json", "--platform", "qemu", "--no-times", "--html", path)
            with open(path) as fh:
                page = fh.read()
        finally:
            os.unlink(path)
        self.assertEqual(rc, 1)
        self.assertIn("logger(10) READY while", page)
        page = page.replace("ctrl deadline misses (500 us)", "")  # a check name with its configured limit, not a result
        self.assertIsNone(re.search(r"[1-9][0-9.,]* ?(us|µs|ms)\b", page))
        self.assertIsNone(re.search(r"[1-9][0-9,]* misses", out + page))

    def test_strip_comments_keeps_strings(self):
        src = 'int a; /* bug here */ char *s = "/* not a comment */"; // tail\nint b;'
        got = explain.strip_comments(src)
        self.assertNotIn("bug here", got)
        self.assertNotIn("tail", got)
        self.assertIn('"/* not a comment */"', got)


if __name__ == "__main__":
    unittest.main()

"""Look-alikes from unmodified rt-tests runs on QNX 8.0 (bench/scenarios/clean-workloads.txt) that must not fail a
gate, next to the real fault each check exists for. Synthetic traces in the traceprinter layout."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from qgate import analyze as A  # noqa: E402
from qgate.trace import parse_file  # noqa: E402
from test_causal import T  # noqa: E402

REAL = os.path.join(HERE, "real", "thirdparty")


def teardown_trace():
    """task (pid 300 tid 4, prio 62) wakes twice in 50 us, then exits. While the process is torn down the kernel makes
    the DEAD thread READY again and RUNNING 10 ms later (rt-migrate-test, QEMU TCG): no wake-up of the task."""
    t = T().proc(0, 300, "/opt/task")
    t.th(10, "READY", 300, 4, 62).th(30, "RUNNING", 300, 4, 62).th(40, "NANOSLEEP", 300, 4, 62)
    t.th(100, "READY", 300, 4, 62).th(130, "RUNNING", 300, 4, 62)
    t.th(140, "DESTROY", 300, 4, 62).th(141, "DEAD", 300, 4, 62)
    t.th(1000, "READY", 300, 4, 62).th(11000, "RUNNING", 300, 4, 62).th(11001, "DEAD", 300, 4, 62)
    return t


def refused_unlock_abba(ret_val: str):
    """The abba lock-order deadlock of test_causal.mutex_trace, plus one unlock by tid 3 of a mutex that tid 5 owns.
    ret_val "-1": the kernel refused it (ptsematest's sender unlocks main's mutex this way, 2,000 times a run): the
    owner word names the real owner, so it says nothing about the decode. ret_val "0": an unlock that worked but
    whose owner word is not the unlocking thread: the decode is wrong, mutex edges go off."""
    t = T().proc(0, 100, "/opt/app")
    t.th(1, "RUNNING", 100, 2)
    t.ev(2, "KER_CALL", "SYNC_MUTEX_LOCK/80").cont(sync_p="0x0000004000001000", count=0, owner="0x00120003")
    t.th(3, "MUTEX", 100, 2).th(4, "RUNNING", 100, 3)
    t.ev(5, "KER_CALL", "SYNC_MUTEX_UNLOCK/81").cont(sync_p="0x0000004000009000", count=0, owner="0x80120005")
    t.ev(5.5, "KER_EXIT", "SYNC_MUTEX_UNLOCK/81", f"ret_val:{ret_val} empty:0x00000000")
    t.ev(6, "KER_CALL", "SYNC_MUTEX_LOCK/80").cont(sync_p="0x0000004000002000", count=0, owner="0x00120002")
    t.th(7, "MUTEX", 100, 3)
    t.proc(20, 1, "procnto").th(5000, "RUNNING", 1, 1)
    return t.trace()


class RefusedUnlock(unittest.TestCase):
    def test_refused_unlock_keeps_mutex_edges_on(self):
        d, _ = A.send_reply_deadlock(refused_unlock_abba("-1,"))
        self.assertEqual((d["owner_word_mismatches"], d["mutex_edges_used"], d["deadlocks"]), (0, True, 1))

    def test_unlock_that_worked_with_a_foreign_owner_word_still_turns_edges_off(self):
        d, _ = A.send_reply_deadlock(refused_unlock_abba("0"))
        self.assertEqual((d["owner_word_mismatches"], d["mutex_edges_used"], d["deadlocks"]), (1, False, 0))


class RealPtsematest(unittest.TestCase):
    """tests/real/thirdparty/ptsematest-tcg-01: 2,004 unlocks the kernel refused (ret_val -1) in one real run."""

    def test_refused_unlocks_leave_mutex_edges_on(self):
        t = parse_file(os.path.join(REAL, "ptsematest-tcg-01.txt.gz"))
        refused = sum(1 for e in t.events if e.cls == "KER_EXIT" and e.name.startswith("SYNC_MUTEX_UNLOCK")
                      and e.params.get("ret_val", "").rstrip(",") == "-1")
        self.assertGreater(refused, 1000)
        d, _ = A.send_reply_deadlock(t)
        self.assertEqual((d["owner_word_mismatches"], d["mutex_edges_used"], d["deadlocks"]), (0, True, 0))
        self.assertGreater(d["owner_word_checked"], 0)


class SchedLatencyAfterDeath(unittest.TestCase):
    sel = A.ThreadSel(label="task", proc="task", tid=4, prio=62)

    def test_teardown_is_not_a_wakeup(self):
        st, spans = A.sched_latency(teardown_trace().trace(), self.sel)
        self.assertEqual(st.n, 2)
        self.assertLess(st.max, 31)

    def test_reused_tid_is_measured_again(self):
        t = teardown_trace()
        t.th(20000, "CREATE", 300, 4, 62).th(20001, "READY", 300, 4, 62).th(25001, "RUNNING", 300, 4, 62)
        st, _ = A.sched_latency(t.trace(), self.sel)
        self.assertEqual(st.n, 3)
        self.assertAlmostEqual(st.max, 5000, delta=1)

    def test_late_wakeup_of_a_live_thread_still_counts(self):
        t = T().proc(0, 300, "/opt/task")
        t.th(10, "READY", 300, 4, 62).th(10010, "RUNNING", 300, 4, 62)
        st, _ = A.sched_latency(t.trace(), self.sel)
        self.assertAlmostEqual(st.max, 10000, delta=1)


if __name__ == "__main__":
    unittest.main()

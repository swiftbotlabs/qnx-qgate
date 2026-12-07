"""blocking_chain through a server that keeps its own priority and defers replies (io-sock does both), and selecting
one of two processes that run the same program. Synthetic traces in the QNX 8.0 traceprinter layout; the real case is
tests/real/thirdparty/mosquitto-*.txt.gz (tests/test_mosquitto.py)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)

from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from test_causal import T  # noqa: E402

VICTIM = A.ThreadSel("client", proc="client", tid=1, prio=30)


def base():
    """client (pid 100, prio 30), server (pid 200, one thread at its own fixed priority 21), mid (pid 300, prio 25),
    low (pid 400, prio 10). The server thread waits in MsgReceive()."""
    t = T().proc(0, 100, "/opt/client").proc(1, 200, "/opt/server").proc(2, 300, "/opt/mid").proc(3, 400, "/opt/low")
    t.th(4, "RUNNING", 200, 1, 21)
    t.ev(5, "KER_CALL", "MSG_RECEIVEV/14").cont(chid="0x00000001", rparts=1)
    t.th(6, "RECEIVE", 200, 1, 21).th(7, "RUNNING", 100, 1, 30)
    return t


def client_send(t, us, rcvid=7):
    t.ev(us, "KER_CALL", "MSG_SENDV/11").cont(coid="0x00000003", sparts=1, rparts=1)
    t.ev(us + 1, "COMM", "SND_MESSAGE", f"rcvid:0x{rcvid:08x} pid:200")


def pending_receive_trace():
    """The client's call wakes the server thread, which stays at 21 (no priority inheritance), so mid (25) runs
    500 us before the server even receives the message: a real inversion, client(30) -REPLY-> server(21)."""
    t = base()
    client_send(t, 10)
    t.th(12, "READY", 200, 1, 21).th(13, "REPLY", 100, 1, 30)
    t.th(14, "RUNNING", 300, 1, 25).th(514, "NANOSLEEP", 300, 1, 25)
    t.th(515, "RUNNING", 200, 1, 21)
    t.ev(516, "COMM", "REC_MESSAGE", "rcvid:0x00000007 pid:200")
    t.ev(517, "KER_EXIT", "MSG_RECEIVEV/14").cont(rcvid="0x00000007", **{"info->pid": 100, "info->tid": 1})
    t.ev(530, "COMM", "REPLY_MESSAGE", "tid:1 pid:100")
    t.th(531, "READY", 100, 1, 30).th(532, "RUNNING", 100, 1, 30)
    t.th(600, "NANOSLEEP", 100, 1, 30).th(601, "RUNNING", 1, 1, 0)
    return t


def deferred_reply_trace():
    """The server receives the client's call and goes back to MsgReceive() without replying (a blocking recv: no data
    yet). Later the same server thread is woken by low's call while mid runs. The client's reply does not depend on
    that thread any more: no inversion of the client."""
    t = base()
    client_send(t, 10)
    t.th(12, "READY", 200, 1, 21).th(13, "REPLY", 100, 1, 30)
    t.th(14, "RUNNING", 200, 1, 21)
    t.ev(15, "COMM", "REC_MESSAGE", "rcvid:0x00000007 pid:200")
    t.ev(16, "KER_EXIT", "MSG_RECEIVEV/14").cont(rcvid="0x00000007", **{"info->pid": 100, "info->tid": 1})
    t.ev(20, "KER_CALL", "MSG_RECEIVEV/14").cont(chid="0x00000001", rparts=1)
    t.th(21, "RECEIVE", 200, 1, 21).th(22, "RUNNING", 400, 1, 10)
    t.ev(30, "KER_CALL", "MSG_SENDV/11").cont(coid="0x00000003", sparts=1, rparts=1)
    t.ev(31, "COMM", "SND_MESSAGE", "rcvid:0x00000008 pid:200")
    t.th(32, "READY", 200, 1, 21).th(33, "REPLY", 400, 1, 10)
    t.th(34, "RUNNING", 300, 1, 25).th(534, "NANOSLEEP", 300, 1, 25)
    t.th(535, "RUNNING", 200, 1, 21)
    t.ev(536, "COMM", "REC_MESSAGE", "rcvid:0x00000008 pid:200")
    t.ev(537, "KER_EXIT", "MSG_RECEIVEV/14").cont(rcvid="0x00000008", **{"info->pid": 400, "info->tid": 1})
    t.ev(540, "COMM", "REPLY_MESSAGE", "tid:1 pid:100")
    t.th(541, "READY", 100, 1, 30).th(542, "RUNNING", 100, 1, 30)
    t.th(600, "NANOSLEEP", 100, 1, 30).th(601, "RUNNING", 1, 1, 0)
    return t


class ServerEdges(unittest.TestCase):
    def test_call_waiting_for_a_fixed_priority_server_thread_is_an_inversion(self):
        d, wins = A.blocking_chain(pending_receive_trace().trace(), VICTIM)
        self.assertEqual(d["windows"], 1)
        self.assertAlmostEqual(d["total_us"], 500, delta=2)
        self.assertEqual(d["longest_chain"], "client/t1(30) -REPLY-> server/t1(21) READY while mid/t1(25) ran")

    def test_deferred_reply_does_not_keep_the_old_server_thread_in_the_chain(self):
        d, wins = A.blocking_chain(deferred_reply_trace().trace(), VICTIM)
        self.assertGreater(d["victim_blocked_us"], 500)   # the client did wait: the check had work to look at
        self.assertEqual((d["windows"], d["total_us"]), (0, 0))

    def test_reply_after_receive_still_followed(self):
        # once the server has the message and is preempted before replying, the chain still ends at it
        t = base()
        client_send(t, 10)
        t.th(12, "READY", 200, 1, 21).th(13, "REPLY", 100, 1, 30).th(14, "RUNNING", 200, 1, 21)
        t.ev(15, "COMM", "REC_MESSAGE", "rcvid:0x00000007 pid:200")
        t.ev(16, "KER_EXIT", "MSG_RECEIVEV/14").cont(rcvid="0x00000007", **{"info->pid": 100, "info->tid": 1})
        t.th(20, "READY", 200, 1, 21).th(21, "RUNNING", 300, 1, 25).th(321, "NANOSLEEP", 300, 1, 25)
        t.th(322, "RUNNING", 200, 1, 21)
        t.ev(330, "COMM", "REPLY_MESSAGE", "tid:1 pid:100")
        t.th(331, "READY", 100, 1, 30).th(332, "RUNNING", 100, 1, 30).th(400, "NANOSLEEP", 100, 1, 30)
        d, _ = A.blocking_chain(t.trace(), VICTIM)
        self.assertEqual(d["windows"], 1)
        self.assertAlmostEqual(d["total_us"], 300, delta=2)

    def test_server_run_at_once_is_followed(self):
        # a server thread above the client runs at once (no THREADY in between): the wait is followed, no window
        t = base()
        client_send(t, 10)
        t.th(12, "REPLY", 100, 1, 30).th(13, "RUNNING", 200, 1, 40)
        t.ev(14, "COMM", "REC_MESSAGE", "rcvid:0x00000007 pid:200")
        t.ev(15, "KER_EXIT", "MSG_RECEIVEV/14").cont(rcvid="0x00000007", **{"info->pid": 100, "info->tid": 1})
        t.ev(20, "COMM", "REPLY_MESSAGE", "tid:1 pid:100")
        t.th(21, "READY", 100, 1, 30).th(22, "RUNNING", 100, 1, 30).th(30, "NANOSLEEP", 100, 1, 30)
        d, _ = A.blocking_chain(t.trace(), VICTIM)
        self.assertEqual((d["victim_waits"], d["victim_waits_followed"], d["followed_to"]), (1, 1, {"server": 1}))
        self.assertEqual(d["windows"], 0)

    def test_too_few_followed_waits_is_not_a_pass(self):
        cfg = {"thread": [{"label": "client", "proc": "client", "tid": 1, "prio": 30}],
               "check": [{"name": "chain", "kind": "blocking_chain", "victim": "client", "max_total_us": 1e9,
                          "min_waits_followed": 2}]}
        checks, _ = gate.run_checks(pending_receive_trace().trace(), cfg)
        self.assertEqual(checks[0].status, "error")
        self.assertIn("min_waits_followed", checks[0].message)
        cfg["check"][0]["min_waits_followed"] = 1
        checks, _ = gate.run_checks(pending_receive_trace().trace(), cfg)
        self.assertEqual(checks[0].status, "pass")
        self.assertIn("1 of 1 waits followed (server 1)", checks[0].message)


def dup2_trace(send_coid: int):
    """A process (pid 100) opens a file on a server (pid 200, chid 3) as coid 3, then a shell's 2>&1 duplicates it:
    ConnectAttach(pid 0, chid 3, index 2, _NTO_COF_DUP2) gives coid 2. It writes on coid `send_coid` while the
    server's only thread is busy: SEND-blocked 500 us, then served."""
    t = T().proc(0, 100, "/opt/app").proc(1, 200, "/opt/fs")
    t.th(2, "RUNNING", 200, 1, 10)
    t.ev(3, "KER_CALL", "MSG_RECEIVEV/14").cont(chid="0x00000003", rparts=1)
    t.th(4, "RECEIVE", 200, 1, 10).th(5, "RUNNING", 100, 1, 10)
    t.ev(6, "KER_CALL", "CONNECT_ATTACH/39").cont(nd="0x0", pid=200, chid="0x00000003", index=0, flags="0x0")
    t.ev(7, "KER_EXIT", "CONNECT_ATTACH/39", "coid:0x00000003 empty:0x00000000")
    t.ev(8, "KER_CALL", "CONNECT_ATTACH/39").cont(nd="0x0", pid=0, chid="0x00000003", index=2, flags="0x00008000")
    t.ev(9, "KER_EXIT", "CONNECT_ATTACH/39", "coid:0x00000002 empty:0x00000000")
    t.th(10, "READY", 100, 1, 10).th(11, "RUNNING", 200, 1, 10)       # the server gets busy with something else
    t.th(20, "READY", 200, 1, 10).th(21, "RUNNING", 100, 1, 10)
    t.ev(30, "KER_CALL", "MSG_SENDV/11").cont(coid=f"0x{send_coid:08x}", sparts=2, rparts=0)
    t.ev(31, "COMM", "SND_MESSAGE", "rcvid:0x00000009 pid:200")
    t.th(32, "SEND", 100, 1, 10).th(33, "RUNNING", 200, 1, 10)
    t.th(533, "RECEIVE", 200, 1, 10)
    t.ev(534, "COMM", "REC_MESSAGE", "rcvid:0x00000009 pid:200")
    t.th(535, "REPLY", 100, 1, 10).th(536, "RUNNING", 200, 1, 10)
    t.ev(540, "COMM", "REPLY_MESSAGE", "tid:1 pid:100")
    t.th(541, "READY", 100, 1, 10).th(542, "RUNNING", 100, 1, 10).th(600, "NANOSLEEP", 100, 1, 10)
    t.th(601, "RUNNING", 1, 1, 0)
    return t.trace()


class Dup2(unittest.TestCase):
    def test_write_on_a_dup2_copy_is_no_deadlock(self):
        # read as a channel of the process itself, the dup'd coid made the writer wait for itself (a 380 us
        # "deadlock" of qrun in one real Mosquitto run, tests/real/thirdparty/mosquitto-below-tcg-02)
        d, _ = A.send_reply_deadlock(dup2_trace(2))
        self.assertEqual((d["deadlocks"], d["total_us"]), (0, 0))

    def test_same_write_on_the_original_coid(self):
        d, _ = A.send_reply_deadlock(dup2_trace(3))
        self.assertEqual((d["deadlocks"], d["total_us"]), (0, 0))


def two_subscribers():
    """Two processes run the same program: pid 500 at priority 10, pid 600 at priority 30. Each process's first
    thread starts at its spawner's priority (10) and takes its own a moment later, as on QNX 8.0. pid 600 waits
    800 us for the CPU once, pid 500 waits 50 us."""
    t = T().proc(0, 500, "/opt/sub").proc(1, 600, "/opt/sub")
    t.th(2, "READY", 500, 1, 10).th(3, "RUNNING", 500, 1, 10).th(4, "NANOSLEEP", 500, 1, 10)
    t.th(5, "READY", 600, 1, 10).th(6, "RUNNING", 600, 1, 30).th(7, "NANOSLEEP", 600, 1, 30)
    t.th(100, "READY", 500, 1, 10).th(150, "RUNNING", 500, 1, 10).th(151, "NANOSLEEP", 500, 1, 10)
    t.th(200, "READY", 600, 1, 30).th(1000, "RUNNING", 600, 1, 30).th(1001, "NANOSLEEP", 600, 1, 30)
    t.th(1100, "READY", 600, 1, 30).th(1101, "RUNNING", 600, 1, 30).th(1102, "NANOSLEEP", 600, 1, 30)
    return t.trace()


class SameProgramTwice(unittest.TestCase):
    def test_prio_picks_the_process(self):
        tr = two_subscribers()
        self.assertEqual(A.ThreadSel("hi", proc="sub", tid=1, prio=30).resolve(tr), (600, 1))
        self.assertEqual(A.ThreadSel("lo", proc="sub", tid=1, prio=10).resolve(tr), (500, 1))

    def test_latency_is_measured_on_that_process_only(self):
        st, _ = A.sched_latency(two_subscribers(), A.ThreadSel("hi", proc="sub", tid=1, prio=30))
        self.assertAlmostEqual(st.max, 800, delta=1)
        st, _ = A.sched_latency(two_subscribers(), A.ThreadSel("lo", proc="sub", tid=1, prio=10))
        self.assertAlmostEqual(st.max, 50, delta=1)

    def test_ambiguous_selector_is_an_error_not_a_guess(self):
        cfg = {"thread": [{"label": "s", "proc": "sub", "tid": 1}],
               "check": [{"name": "lat", "kind": "sched_latency", "thread": "s", "max_us": 10000},
                         {"name": "chain", "kind": "blocking_chain", "victim": "s", "max_total_us": 0}]}
        checks, _ = gate.run_checks(two_subscribers(), cfg)
        self.assertEqual([c.status for c in checks], ["error", "error"])


if __name__ == "__main__":
    unittest.main()

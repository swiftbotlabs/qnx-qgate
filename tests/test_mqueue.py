"""Message-queue waits (QNX 8.0 kernel queues): the chain check follows a receiver waiting on an empty queue to the
thread that sends on that queue, so a low-priority writer preempted by medium-priority work is a priority inversion,
like a mutex held by a preempted low-priority thread. Synthetic traces in the traceprinter layout."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.dirname(HERE))

from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from test_causal import T  # noqa: E402


def mq_trace(medium_prio: int, writer_fd: int = 3, cross_process: bool = False, first_send: bool = False):
    """ctrl (pid 300 tid 1, prio 50) waits to receive on queue fd 3; its writer is sensor (prio 10), in pid 300, or in
    pid 500 when cross_process (a queue shared through the mqueue server: another process, another descriptor).
    While ctrl waits, hog (pid 400, prio `medium_prio`) runs 800 us and keeps the READY writer off the CPU."""
    wpid = 500 if cross_process else 300
    t = T().proc(0, 300, "/opt/ctrl").proc(1, 400, "/opt/hog")
    if cross_process:
        t.proc(2, 500, "/opt/sensor")
    t.th(5, "RUNNING", wpid, 2, 10)
    if not first_send:  # the writer has sent on the queue before ctrl's wait
        t.ev(6, "KER_CALL", "MSG_QUEUE_SEND/94").cont(fd=writer_fd, msglen=8, priority=1)
        t.ev(7, "KER_EXIT", "MSG_QUEUE_SEND/94", "ret_val:0")
    t.th(8, "READY", wpid, 2, 10).th(9, "RUNNING", 300, 1, 50)
    t.ev(10, "KER_EXIT", "MSG_QUEUE_RECEIVE/95")
    # ctrl waits for the next message
    t.ev(20, "KER_CALL", "MSG_QUEUE_RECEIVE/95").cont(fd=3, msglen=8)
    t.th(21, "MQ_RECEIVE", 300, 1, 50).th(22, "RUNNING", wpid, 2, 10)
    # an interrupt makes hog READY; it preempts the writer
    t.th(100, "READY", 400, 1, medium_prio).th(101, "READY", wpid, 2, 10).th(102, "RUNNING", 400, 1, medium_prio)
    t.ev(900, "KER_CALL", "TIMER_TIMEOUT/75")
    t.th(901, "NANOSLEEP", 400, 1, medium_prio).th(902, "RUNNING", wpid, 2, 10)
    t.ev(910, "KER_CALL", "MSG_QUEUE_SEND/94").cont(fd=writer_fd, msglen=8, priority=1)
    t.th(911, "READY", 300, 1, 50)
    t.ev(912, "KER_EXIT", "MSG_QUEUE_SEND/94", "ret_val:0")
    t.th(913, "READY", wpid, 2, 10).th(914, "RUNNING", 300, 1, 50)
    t.ev(915, "KER_EXIT", "MSG_QUEUE_RECEIVE/95")
    t.ev(1000, "KER_CALL", "TIMER_TIMEOUT/75")
    return t.trace()


CTRL = A.ThreadSel(label="ctrl", proc="ctrl", tid=1, prio=50)


class MqueueChain(unittest.TestCase):
    def test_preempted_writer_is_an_inversion(self):
        d, w = A.blocking_chain(mq_trace(30), CTRL)
        self.assertEqual(d["mq_waits"], 1)
        self.assertEqual(d["mq_waits_followed"], 1)
        self.assertEqual(d["windows"], 1)
        self.assertGreater(d["longest_us"], 700)
        self.assertIn("ctrl/t1(50) -MQ-> ctrl/t2(10) READY while hog/t1(30) ran", d["longest_chain"])

    def test_higher_priority_work_is_no_inversion(self):
        d, _ = A.blocking_chain(mq_trace(60), CTRL)
        self.assertEqual(d["mq_waits_followed"], 1)
        self.assertEqual(d["windows"], 0)

    def test_a_thread_below_the_writer_is_dispatch_latency_not_inversion(self):
        # hog at 5 < sensor at 10: the kernel owes sensor the CPU at once, no program design is at fault
        d, _ = A.blocking_chain(mq_trace(5), CTRL)
        self.assertEqual(d["mq_waits_followed"], 1)
        self.assertEqual(d["windows"], 0)

    def test_a_sender_on_another_queue_is_not_the_writer(self):
        d, _ = A.blocking_chain(mq_trace(30, writer_fd=4), CTRL)
        self.assertEqual(d["mq_waits"], 1)
        self.assertEqual(d["mq_waits_followed"], 0)
        self.assertEqual(d["windows"], 0)

    def test_a_queue_shared_with_another_process_is_counted_not_followed(self):
        d, _ = A.blocking_chain(mq_trace(30, cross_process=True), CTRL)
        self.assertEqual(d["mq_waits"], 1)
        self.assertEqual(d["mq_waits_followed"], 0)
        self.assertEqual(d["windows"], 0)

    def test_a_thread_that_has_not_written_yet_is_not_taken_for_the_writer(self):
        # start-up: rt-tests pmqtest's sender runs at the default priority until it raises its own, before its first
        # send; the receiver already waits. Following that wait would be a guess, so it is counted, not followed.
        d, _ = A.blocking_chain(mq_trace(30, first_send=True), CTRL)
        self.assertEqual(d["mq_waits"], 1)
        self.assertEqual(d["mq_waits_followed"], 0)
        self.assertEqual(d["windows"], 0)

    def test_gate_with_min_mq_waits_refuses_a_trace_without_queue_waits(self):
        cfg = {"thread": [{"label": "ctrl", "proc": "ctrl", "tid": 1, "prio": 50}],
               "check": [{"name": "mq", "kind": "blocking_chain", "victim": "ctrl", "max_total_us": 0, "min_mq_waits": 1}]}
        checks, _ = gate.run_checks(mq_trace(30), cfg, platform="qemu")
        self.assertEqual(checks[0].status, "fail")
        self.assertIn("1 message-queue wait(s), 1 followed", checks[0].message)
        cfg["check"][0]["min_mq_waits"] = 2      # the trace holds one wait: the check examined too little
        checks, _ = gate.run_checks(mq_trace(30), cfg, platform="qemu")
        self.assertEqual(checks[0].status, "error")


if __name__ == "__main__":
    unittest.main()

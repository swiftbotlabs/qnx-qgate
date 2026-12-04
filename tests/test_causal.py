"""Send/Reply deadlock, interrupt-to-thread latency and pulse backlog on small synthetic traces in the QNX 8.0
traceprinter layout. Each check is shown firing on the broken shape and staying quiet on the healthy look-alike
(the look-alikes are the cases a naive rule would flag: a deferred reply, a dropped tick, a short burst)."""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))

from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from qgate.trace import parse_lines  # noqa: E402

CPS = 1_000_000_000  # 1 cycle = 1 ns


class T:
    """Tiny traceprinter-text writer: times in microseconds."""

    def __init__(self):
        self.lines = ["TRACEPRINTER version 1.02", f"  TRACE_CYCLES_PER_SEC:: {CPS}", " -- KERNEL EVENTS -- "]

    def ev(self, us, cls, name, params=""):
        self.lines.append(f"t:0x{0x100000000 + int(us * 1000):x} CPU:00 {cls:<15} :{name:<18} {params}".rstrip())
        return self

    def cont(self, **kv):
        for k, v in kv.items():
            self.lines.append(f"{'':>22}{k}:{v}")
        return self

    def proc(self, us, pid, name):
        return self.ev(us, "PROCESS", "PROCCREATE_NAME").cont(ppid=1, pid=pid, name=name)

    def th(self, us, st, pid, tid, prio=20):
        return self.ev(us, "THREAD", f"TH{st}", f"pid:{pid} tid:{tid} priority:{prio} policy:1")

    def trace(self):
        return parse_lines([ln + "\n" for ln in self.lines])


def send_reply_ring(close_ring: bool, deferred: bool = False, mixed: bool = False):
    """Node A (pid 100) and node B (pid 200), one thread each. A sends to B; B then sends back to A.

    close_ring=False: B reports with a pulse instead, replies, and A goes on.
    deferred=True: B instead parks the request and waits in MsgReceive (a deferred reply): A is REPLY-blocked a
    long time, but B is not blocked on anyone, so it is no deadlock."""
    t = T().proc(0, 100, "/opt/node").proc(1, 200, "/opt/node")
    t.th(2, "RUNNING", 100, 1)
    # both connect to each other's channel (chid 1), coids 3 (A->B) and 4 (B->A)
    t.ev(3, "KER_CALL", "CONNECT_ATTACH/39").cont(nd="0x0", pid=200, chid="0x1", index=0, flags="0x0")
    t.ev(4, "KER_EXIT", "CONNECT_ATTACH/39", "coid:0x00000003 empty:0x00000000")
    t.th(5, "READY", 100, 1).th(6, "RUNNING", 200, 1)
    t.ev(7, "KER_CALL", "CONNECT_ATTACH/39").cont(nd="0x0", pid=100, chid="0x1", index=0, flags="0x0")
    t.ev(8, "KER_EXIT", "CONNECT_ATTACH/39", "coid:0x00000004 empty:0x00000000")
    t.ev(9, "KER_CALL", "MSG_RECEIVEV/14").cont(chid="0x00000001", rparts=1)
    t.th(10, "RECEIVE", 200, 1).th(11, "RUNNING", 100, 1)
    # A: MsgSend to B -> B receives (info == NULL: info->pid 0, paired by rcvid)
    t.ev(20, "KER_CALL", "MSG_SENDV/11").cont(coid="0x00000003", sparts=1, rparts=0)
    t.ev(21, "COMM", "SND_MESSAGE", "rcvid:0x00000007 pid:200")
    t.th(22, "REPLY", 100, 1).th(23, "RUNNING", 200, 1)
    t.ev(24, "COMM", "REC_MESSAGE", "rcvid:0x00000007 pid:200")
    t.ev(25, "KER_EXIT", "MSG_RECEIVEV/14").cont(rcvid="0x00000007", **{"info->pid": 0, "info->tid": 0})
    if mixed:
        # B's receiving thread needs a mutex held by B's second thread, which is sending to A: a ring of
        # A -REPLY-> B/t1 -MUTEX-> B/t2 -SEND-> A (close_ring=False: B/t2 is merely busy, no ring)
        t.ev(30, "KER_CALL", "SYNC_MUTEX_LOCK/80").cont(sync_p="0x0000004000001000", count=0, owner="0x00120002")
        t.th(31, "MUTEX", 200, 1).th(32, "RUNNING", 200, 2)
        if close_ring:
            t.ev(33, "KER_CALL", "MSG_SENDV/11").cont(coid="0x00000004", sparts=1, rparts=0)
            t.ev(34, "COMM", "SND_MESSAGE", "rcvid:0x00000003 pid:100")
            t.th(35, "SEND", 200, 2)
        else:
            t.th(35, "NANOSLEEP", 200, 2)
        t.th(36, "RUNNING", 1, 1, 0).th(5000, "READY", 1, 1, 0).th(5001, "RUNNING", 1, 1, 0)
    elif deferred:
        t.ev(30, "KER_CALL", "MSG_RECEIVEV/14").cont(chid="0x00000001", rparts=1)
        t.th(31, "RECEIVE", 200, 1)
        t.th(5000, "READY", 1, 1, 0).th(5001, "RUNNING", 1, 1, 0)
    elif close_ring:
        t.ev(30, "KER_CALL", "MSG_SENDV/11").cont(coid="0x00000004", sparts=1, rparts=0)
        t.ev(31, "COMM", "SND_MESSAGE", "rcvid:0x00000002 pid:100")
        t.th(32, "SEND", 200, 1)
        t.th(33, "RUNNING", 1, 1, 0).th(5000, "READY", 1, 1, 0).th(5001, "RUNNING", 1, 1, 0)
    else:
        t.ev(30, "KER_CALL", "MSG_SEND_PULSE/20").cont(coid="0x00000004", priority=20, code="0x2", value="0x0")
        t.ev(31, "COMM", "SND_PULSE", "scoid:0x00010001 pid:100")
        t.ev(32, "KER_CALL", "MSG_REPLYV/15").cont(rcvid="0x00000007", sparts=0)
        t.ev(33, "COMM", "REPLY_MESSAGE", "tid:1 pid:100")
        t.th(34, "READY", 100, 1)
        t.ev(35, "KER_CALL", "MSG_RECEIVEV/14").cont(chid="0x00000001", rparts=1)
        t.th(36, "RECEIVE", 200, 1).th(37, "RUNNING", 100, 1)
        t.th(5000, "NANOSLEEP", 100, 1).th(5001, "RUNNING", 1, 1, 0)
    return t.trace()


class DeadlockTests(unittest.TestCase):
    def test_send_reply_ring_is_a_deadlock(self):
        d, wins = A.send_reply_deadlock(send_reply_ring(close_ring=True))
        self.assertEqual(d["deadlocks"], 1)
        self.assertAlmostEqual(d["first_at_us"], 32 - 0, delta=1)
        self.assertTrue(d["still_deadlocked_at_end"])
        self.assertEqual(d["cycle"], "node[100]/t1 -REPLY-> node[200]/t1 -SEND-> node[100]/t1")
        self.assertAlmostEqual(d["total_us"], 5001 - 32, delta=1)

    def test_pulse_back_is_no_deadlock(self):
        d, wins = A.send_reply_deadlock(send_reply_ring(close_ring=False))
        self.assertEqual((d["deadlocks"], wins), (0, []))
        self.assertEqual(d["send_edges_mapped"], 2)   # it did see the connections: not a blind pass
        self.assertEqual(d["reply_edges"], 1)

    def test_deferred_reply_is_no_deadlock(self):
        # the client waits 5 ms for a reply, but the server is in MsgReceive: it can still reply
        d, _ = A.send_reply_deadlock(send_reply_ring(close_ring=False, deferred=True))
        self.assertEqual(d["deadlocks"], 0)

    def test_gate_fails_ring_and_scopes_by_process(self):
        cfg = {"check": [{"name": "dl", "kind": "deadlock"}]}
        checks, _ = gate.run_checks(send_reply_ring(close_ring=True), cfg, platform="qemu")
        self.assertEqual(checks[0].status, "fail")
        self.assertIn("still deadlocked at end of trace", checks[0].message)
        cfg = {"check": [{"name": "dl", "kind": "deadlock", "proc": "other"}]}
        checks, _ = gate.run_checks(send_reply_ring(close_ring=True), cfg, platform="qemu")
        self.assertEqual(checks[0].status, "pass")   # the ring does not involve process "other"

    def test_gate_deadlock_check_with_nothing_to_examine_is_an_error(self):
        # a trace with threads but no MsgSend/MsgReceive at all: the check saw nothing, so it must not pass
        t = T().proc(0, 100, "/opt/idle")
        t.th(1, "RUNNING", 100, 1).th(2, "NANOSLEEP", 100, 1).th(500, "READY", 100, 1).th(501, "RUNNING", 100, 1)
        checks, _ = gate.run_checks(t.trace(), {"check": [{"name": "dl", "kind": "deadlock"}]}, platform="qemu")
        self.assertEqual(checks[0].status, "error")
        checks, _ = gate.run_checks(send_reply_ring(close_ring=False), {"check": [{"name": "dl", "kind": "deadlock"}]},
                                    platform="qemu")
        self.assertEqual(checks[0].status, "pass")
        self.assertIn("messages paired", checks[0].message)


def mutex_trace(kind: str):
    """Two threads of one process (pid 100), tid 2 and tid 3, and two mutexes. The kernel logs each SyncMutexLock
    call with the mutex's owner word (low 16 bits = owner tid).

    abba:     tid 2 waits for a mutex owned by tid 3, tid 3 for one owned by tid 2: a lock-order deadlock.
    busy:     tid 2 waits for tid 3's mutex, tid 3 is just running and sleeping: contention, no deadlock.
    stale:    tid 2 once waited on a mutex of tid 3's and got it; later it re-takes a mutex after a condvar wait (no
              SyncMutexLock call of its own, so no known owner) while tid 3 waits for tid 2: not provably a ring.
    mismatch: like abba, but an unlock shows the owner word does not decode to the unlocking thread: no mutex edges."""
    t = T().proc(0, 100, "/opt/app")
    t.th(1, "RUNNING", 100, 2)
    t.ev(2, "KER_CALL", "SYNC_MUTEX_LOCK/80").cont(sync_p="0x0000004000001000", count=0, owner="0x00120003")
    t.th(3, "MUTEX", 100, 2)
    if kind == "stale":
        t.th(4, "RUNNING", 100, 3)
        t.ev(5, "KER_CALL", "SYNC_MUTEX_UNLOCK/81").cont(sync_p="0x0000004000001000", count=0, owner="0x80120003")
        t.th(6, "READY", 100, 2).th(7, "NANOSLEEP", 100, 3).th(8, "RUNNING", 100, 2)
        t.ev(9, "KER_CALL", "SYNC_CONDVAR_WAIT/82").cont(sync_p="0x0000004000003000", mutex_p="0x0000004000001000")
        t.th(10, "CONDVAR", 100, 2).th(11, "RUNNING", 100, 3)
        t.ev(12, "KER_CALL", "SYNC_MUTEX_LOCK/80").cont(sync_p="0x0000004000002000", count=0, owner="0x00120002")
        t.th(13, "MUTEX", 100, 3)
        t.th(14, "MUTEX", 100, 2)            # woken from the condvar, re-taking its mutex: owner not in the trace
    else:
        t.th(4, "RUNNING", 100, 3)
        if kind == "mismatch":
            t.ev(5, "KER_CALL", "SYNC_MUTEX_UNLOCK/81").cont(sync_p="0x0000004000009000", count=0, owner="0x80120005")
        if kind == "busy":
            t.th(6, "NANOSLEEP", 100, 3)
        else:
            t.ev(6, "KER_CALL", "SYNC_MUTEX_LOCK/80").cont(sync_p="0x0000004000002000", count=0, owner="0x00120002")
            t.th(7, "MUTEX", 100, 3)
    t.proc(20, 1, "procnto").th(5000, "RUNNING", 1, 1)
    return t.trace()


class MutexDeadlock(unittest.TestCase):
    def test_abba_lock_order_is_a_deadlock(self):
        d, wins = A.send_reply_deadlock(mutex_trace("abba"))
        self.assertEqual(d["deadlocks"], 1)
        self.assertTrue(d["still_deadlocked_at_end"])
        self.assertIn("/t2 -MUTEX->", d["cycle"])
        self.assertIn("/t3 -MUTEX->", d["cycle"])
        self.assertGreater(wins[0][1] - wins[0][0], 4900)

    def test_contention_without_a_ring_is_no_deadlock(self):
        d, _ = A.send_reply_deadlock(mutex_trace("busy"))
        self.assertEqual((d["deadlocks"], d["mutex_waits"]), (0, 1))

    def test_an_old_lock_call_never_names_the_owner_of_a_later_wait(self):
        d, _ = A.send_reply_deadlock(mutex_trace("stale"))
        self.assertEqual(d["deadlocks"], 0)
        self.assertEqual(d["owner_word_checked"], 1)

    def test_owner_word_that_does_not_decode_turns_mutex_edges_off(self):
        d, _ = A.send_reply_deadlock(mutex_trace("mismatch"))
        self.assertEqual((d["deadlocks"], d["owner_word_mismatches"], d["mutex_edges_used"]), (0, 1, False))

    def test_ring_of_messages_and_a_mutex_is_a_deadlock(self):
        d, _ = A.send_reply_deadlock(send_reply_ring(close_ring=True, mixed=True))
        self.assertEqual(d["deadlocks"], 1)
        for edge in ("-REPLY->", "-MUTEX->", "-SEND->"):
            self.assertIn(edge, d["cycle"])
        d, _ = A.send_reply_deadlock(send_reply_ring(close_ring=False, mixed=True))
        self.assertEqual(d["deadlocks"], 0)

    def test_gate_reports_the_mutex_ring(self):
        checks, _ = gate.run_checks(mutex_trace("abba"), {"check": [{"name": "dl", "kind": "deadlock"}]},
                                    platform="qemu")
        self.assertEqual(checks[0].status, "fail")
        self.assertIn("-MUTEX->", checks[0].message)


def irq_trace(starve_ms: float):
    """Handler (pid 300 tid 2) on intr 2, period 1000 us, 10 periods. Between 3 ms and 3 ms + starve_ms the
    handler is READY behind a load (pid 300 tid 3): the line stays masked, so no INT_DELIVER happens then.
    One tick at 8 ms is simply absent while the handler waits (an emulator dropping a tick)."""
    t = T().proc(0, 300, "/opt/drv")
    t.th(1, "INTR", 300, 2, 60)
    us, busy_until = 1000, 0.0
    while us <= 12000:
        if us == 8000 or us < busy_until:
            us += 1000
            continue
        t.ev(us, "INTERRUPT", "INT_DELIVER", "intr_id:0x2(2)")
        t.th(us + 5, "READY", 300, 2, 60)
        if us == 3000 and starve_ms:
            t.th(us + 6, "RUNNING", 300, 3, 30)
            run = us + starve_ms * 1000
            busy_until = run
            t.th(run, "READY", 300, 3, 30)
        else:
            run = us + 20
        t.th(run + 1, "RUNNING", 300, 2, 60)
        t.th(run + 30, "INTR", 300, 2, 60)
        us += 1000
    return t.trace()


HANDLER = A.ThreadSel("h", proc="drv", tid=2)


class IrqTests(unittest.TestCase):
    def test_starved_handler_misses_interrupts(self):
        d, spans = A.irq_latency(irq_trace(3.5), HANDLER, "2", period_us=1000)
        self.assertEqual(d["missed"], 3)        # 4, 5, 6 ms: due while the handler was still READY
        self.assertEqual(d["absent"], 1)        # 8 ms: absent while it waited -> not its fault
        self.assertAlmostEqual(d["latency_us"]["max"], 3501, delta=1)

    def test_healthy_handler_with_a_dropped_tick_passes(self):
        d, _ = A.irq_latency(irq_trace(0), HANDLER, "2", period_us=1000)
        self.assertEqual((d["missed"], d["absent"], d["overruns"]), (0, 1, 0))
        self.assertAlmostEqual(d["latency_us"]["max"], 21, delta=1)

    def test_gate_never_passes_without_wakeups(self):
        cfg = {"thread": [{"label": "h", "proc": "drv", "tid": 2}],
               "check": [{"name": "irq", "kind": "irq_latency", "thread": "h", "intr": "7", "metric": "missed",
                          "max_missed": 0}]}
        checks, _ = gate.run_checks(irq_trace(0), cfg, platform="qemu")
        self.assertEqual(checks[0].status, "error")   # interrupt 7 never woke it: nothing checked is no pass


def pulse_trace(work_us: float, n: int = 20, period_us: float = 100):
    t = T().proc(0, 400, "/opt/app")
    t.ev(1, "COMM", "SND_PULSE", "scoid:0x00010001 pid:999")   # another process's pulses: ignored
    busy = 0.0
    pending: list[float] = []
    for i in range(n):
        s = 10 + i * period_us
        while pending and busy <= s:
            t.ev(busy, "COMM", "REC_PULSE", "scoid:0x00010001 pid:400")
            pending.pop(0)
            busy += work_us
        t.ev(s, "COMM", "SND_PULSE", "scoid:0x00010001 pid:400")
        pending.append(s)
        if busy < s:
            busy = s
    end = 10 + n * period_us
    while pending and busy <= end:   # whatever the consumer gets to before the trace ends
        t.ev(busy, "COMM", "REC_PULSE", "scoid:0x00010001 pid:400")
        pending.pop(0)
        busy += work_us
    t.th(end, "RUNNING", 1, 1, 0)
    return t.trace()


class PulseTests(unittest.TestCase):
    def test_slow_consumer_builds_a_backlog(self):
        d, spans = A.pulse_backlog(pulse_trace(work_us=150), {400})
        self.assertEqual(d["sent"], 20)
        self.assertGreaterEqual(d["max_depth"], 7)
        self.assertGreater(d["final_depth"], 5)
        self.assertGreater(d["queued_pct"], 25)
        self.assertTrue(spans)

    def test_fast_consumer_stays_at_one(self):
        d, spans = A.pulse_backlog(pulse_trace(work_us=50), {400})
        self.assertEqual((d["sent"], d["max_depth"], d["final_depth"], d["queued_pct"]), (20, 1, 0, 0.0))
        self.assertEqual(spans, [])

    def test_gate_on_queued_share(self):
        cfg = {"thread": [{"label": "c", "proc": "app", "tid": 2}],
               "check": [{"name": "keeps up", "kind": "pulse_backlog", "receiver": "c", "metric": "queued_pct",
                          "max_pct": 5}]}
        slow, _ = gate.run_checks(pulse_trace(work_us=150), cfg, platform="qemu")
        fast, _ = gate.run_checks(pulse_trace(work_us=50), cfg, platform="qemu")
        self.assertEqual((slow[0].status, fast[0].status), ("fail", "pass"))

    def test_gate_receiver_without_pulses_is_an_error(self):
        cfg = {"thread": [{"label": "c", "proc": "nobody", "tid": 2}],
               "check": [{"name": "p", "kind": "pulse_backlog", "receiver": "c", "max_depth": 8}]}
        checks, _ = gate.run_checks(pulse_trace(work_us=50), cfg, platform="qemu")
        self.assertEqual(checks[0].status, "error")


class FailClosedTests(unittest.TestCase):
    def test_inversion_with_absent_victim_is_an_error_not_a_pass(self):
        cfg = {"thread": [{"label": "v", "proc": "nobody", "tid": 2, "prio": 50}],
               "check": [{"name": "inv", "kind": "inversion", "victim": "v", "max_total_us": 0}]}
        checks, _ = gate.run_checks(pulse_trace(work_us=50), cfg, platform="qemu")
        self.assertEqual(checks[0].status, "error")


if __name__ == "__main__":
    unittest.main()

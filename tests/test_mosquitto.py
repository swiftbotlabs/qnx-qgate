"""Eclipse Mosquitto 2.0.23, unmodified, on QNX 8.0 (third_party/mosquitto, bench/scenarios/mosquitto*.txt): real
kernel traces of one broker and four MQTT clients talking through io-sock, committed in tests/real/thirdparty/.

  mosquitto-above-tcg-03     control clients at 30 / 25, above io-sock's own priority 21  -> chain check FAILS
  mosquitto-iosock40-tcg-02  the same programs and priorities, io-sock started at 40      -> passes
  mosquitto-below-tcg-02     control clients at 20 / 15, at or below io-sock              -> passes
                             (its deadlock check once flagged qrun waiting on itself: a dup2'd coid, now followed)

The verdicts themselves are in tests/real/MANIFEST (tests/test_real_causal.py); this file checks what is behind them.
A missing capture fails, never skips.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from qgate import analyze as A  # noqa: E402
from qgate import gate  # noqa: E402
from qgate.trace import parse_file  # noqa: E402

REAL = os.path.join(HERE, "real", "thirdparty")
_cache: dict = {}


def cap(name):
    p = os.path.join(REAL, name + ".txt.gz")
    if not os.path.isfile(p):
        raise AssertionError(f"missing capture {p}")
    if p not in _cache:
        _cache[p] = parse_file(p)
    return _cache[p]


def checks(name, cfg, plat):
    cs, _ = gate.run_checks(cap(name), gate.load_config(os.path.join(ROOT, "examples", cfg)), None, plat)
    return {c.name: c for c in cs}


SUB = "control subscriber blocking chain inversion"
PUB = "control publisher blocking chain inversion"
DEADLOCK = "no Send/Reply or mutex deadlock"


def iosock_prios(t):
    pids = {p for p, n in t.proc_names.items() if n == "io-sock"}
    seen: dict[int, int] = {}
    for e in t.events:
        if e.cls == "THREAD" and "priority" in e.params and (pt := e.pid_tid()) and pt[0] in pids:
            p = int(e.params["priority"], 0)
            seen[p] = seen.get(p, 0) + 1
    return seen


class AboveIoSock(unittest.TestCase):
    name = "mosquitto-above-tcg-03"

    def test_chain_check_fails_through_io_sock(self):
        c = checks(self.name, "mosquitto.toml", "qemu")
        self.assertEqual(c[SUB].status, "fail")
        self.assertEqual(c[PUB].status, "fail")
        d = c[SUB].detail
        self.assertGreaterEqual(d["victim_waits_followed"], 800)        # it examined the subscriber's calls
        self.assertGreaterEqual(d["followed_to"]["io-sock"], 800)
        self.assertTrue(d["longest_chain"].startswith("ctl_sub(30) -REPLY-> io-sock/t"), d["longest_chain"])
        # most of the window time is io-sock's other threads at 21 going first; some of it is the priority-25
        # control publisher running while the io-sock thread holding the priority-30 call waits READY at 21
        by = d["ran_instead_by_process"]
        self.assertGreater(by["io-sock"]["us"], 0.5 * d["total_us"])
        self.assertGreaterEqual(by["ctl_pub"]["windows"], 1)

    def test_io_sock_kept_its_own_priority(self):
        # what makes it an inversion: io-sock's threads stay at 21 while they hold a priority-30 client's call
        seen = iosock_prios(cap(self.name))
        self.assertGreater(seen.get(21, 0), 0.99 * sum(seen.values()))

    def test_two_mosquitto_sub_processes_are_told_apart_by_priority(self):
        t = cap(self.name)
        subs = sorted(p for p, n in t.proc_names.items() if n == "mosquitto_sub")
        self.assertEqual(len(subs), 2)
        hi = A.ThreadSel("ctl_sub", proc="mosquitto_sub", tid=1, prio=30).resolve(t)
        lo = A.ThreadSel("logger", proc="mosquitto_sub", tid=1, prio=10).resolve(t)
        self.assertEqual(sorted([hi[0], lo[0]]), subs)
        self.assertIsNone(A.ThreadSel("any", proc="mosquitto_sub", tid=1).resolve(t))   # ambiguous: no guess

    def test_no_deadlock_among_thousands_of_messages(self):
        c = checks(self.name, "mosquitto.toml", "qemu")[DEADLOCK]
        self.assertEqual(c.status, "pass")
        self.assertGreater(c.detail["messages"], 5000)


class IoSockAt40(unittest.TestCase):
    name = "mosquitto-iosock40-tcg-02"

    def test_same_programs_pass_when_io_sock_outranks_them(self):
        c = checks(self.name, "mosquitto.toml", "qemu")
        for k in (SUB, PUB, DEADLOCK):
            self.assertEqual(c[k].status, "pass", f"{k}: {c[k].message}")
        self.assertGreaterEqual(c[SUB].detail["followed_to"]["io-sock"], 800)
        self.assertEqual(c[SUB].detail["windows"], 0)

    def test_io_sock_ran_at_40(self):
        seen = iosock_prios(cap(self.name))
        self.assertGreater(seen.get(40, 0), 0.99 * sum(seen.values()))


class BelowIoSock(unittest.TestCase):
    name = "mosquitto-below-tcg-02"

    def test_clients_at_or_below_io_sock_pass(self):
        c = checks(self.name, "mosquitto-below.toml", "qemu")
        for k in (SUB, PUB, DEADLOCK):
            self.assertEqual(c[k].status, "pass", f"{k}: {c[k].message}")
        self.assertGreaterEqual(c[SUB].detail["followed_to"]["io-sock"], 800)

    def test_write_on_a_dup2_coid_is_no_deadlock(self):
        # qrun writes its exit line to stderr, a dup2() copy (the shell's 2>&1) of the log file's connection. Read
        # as a channel of qrun itself, that write made qrun "wait for itself" for 380 us in this run.
        t = cap(self.name)
        dups = sum(1 for e in t.events if e.cls == "KER_CALL" and e.name.startswith("CONNECT_ATTACH")
                   and int(e.params.get("flags", "0"), 0) & A._NTO_COF_DUP2)
        self.assertGreater(dups, 10)
        d, _ = A.send_reply_deadlock(t)
        self.assertEqual((d["deadlocks"], d["total_us"]), (0, 0))
        self.assertGreater(d["messages"], 5000)


if __name__ == "__main__":
    unittest.main()

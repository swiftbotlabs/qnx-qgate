"""An upstream bug before and after its fix release, on QNX 8.0 (third_party/mosquitto/cbswap.c,
bench/scenarios/mosquitto-upstream.txt): the same threaded MQTT client linked against libmosquitto 2.0.20 and 2.0.21,
both unmodified, real kernel traces committed in tests/real/thirdparty/.

  mosquitto-upstream-before-09  libmosquitto 2.0.20: on_message runs with callback_mutex held; the network thread
                                waits for the app lock, the control thread holding it waits for callback_mutex
                                -> deadlock check FAILS with a two-thread MUTEX ring inside cbswap
  mosquitto-upstream-after-04   libmosquitto 2.0.21: the handler runs after callback_mutex is released
                                -> passes, although the two threads still contend for the app lock

The exit codes are in tests/real/MANIFEST (tests/test_real_causal.py); this file checks what is behind them.
A missing capture fails, never skips.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
from qgate import analyze as A  # noqa: E402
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


def cbswap_pid(t, ver):
    pids = [p for p, n in t.proc_names.items() if n == f"cbswap-{ver}"]
    if len(pids) != 1:
        raise AssertionError(f"expected one cbswap-{ver} process, found {pids}")
    return pids[0]


class Before(unittest.TestCase):
    name = "mosquitto-upstream-before-09"

    def test_two_thread_mutex_ring_inside_the_client(self):
        t = cap(self.name)
        pid = cbswap_pid(t, "2.0.20")
        d, windows = A.send_reply_deadlock(t)
        self.assertEqual(d["deadlocks"], 1)
        self.assertEqual(len(windows), 1)
        ring = d["cycle"]
        self.assertEqual(ring, f"cbswap-2.0.20[{pid}]/t1 -MUTEX-> cbswap-2.0.20[{pid}]/t3 -MUTEX-> cbswap-2.0.20[{pid}]/t1")
        self.assertTrue(d["still_deadlocked_at_end"] or windows[0][1] > windows[0][0])

    def test_ring_rests_on_checked_mutex_owners(self):
        # MUTEX edges come from the owner word the kernel logs with each SyncMutexLock(); they are used only when
        # the decode matched every unlock in the trace
        d, _ = A.send_reply_deadlock(cap(self.name))
        self.assertTrue(d["mutex_edges_used"])
        self.assertEqual(d["owner_word_mismatches"], 0)
        self.assertGreater(d["owner_word_checked"], 0)


class After(unittest.TestCase):
    name = "mosquitto-upstream-after-04"

    def test_same_client_no_deadlock_yet_still_contended(self):
        t = cap(self.name)
        cbswap_pid(t, "2.0.21")
        d, windows = A.send_reply_deadlock(t)
        self.assertEqual((d["deadlocks"], d["total_us"]), (0, 0))
        self.assertEqual(windows, [])
        self.assertGreater(d["mutex_waits"], 0)        # the threads did wait on each other's lock; each wait ended
        self.assertGreater(d["messages"], 5000)


if __name__ == "__main__":
    unittest.main()

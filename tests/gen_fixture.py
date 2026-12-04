"""Generate SYNTHETIC traceprinter-format fixtures for the unit tests.

These are not real QNX traces. They imitate the documented traceprinter text layout
(QNX SDP 8.0 Utilities Reference) so the parser and analyzers can be tested before a
target is available. Real traces from QEMU replace them in tests/real/ once captured.

Scenario (one CPU, 1 GHz cycle counter, 300 cycles of a 1 kHz loop):
  ctrl   (pid 4100 tid 1, prio 50) periodic control loop, user events 1=tick 2=done
  logger (pid 4101 tid 1, prio 10) shares a mutex with ctrl, holds it every 10th cycle
  telem  (pid 4102 tid 1, prio 30) unrelated CPU-heavy thread, wakes in that window
  client (pid 4103 tid 1) MsgSend to server (pid 4104) every 5th cycle
With --no-pi the mutex has no priority inheritance, so telem runs while ctrl waits.
"""
from __future__ import annotations

import argparse
import random

HZ = 1_000_000_000
START = 0xF0000000  # forces a 32-bit roll-over of the lsb during the trace


def gen(no_pi: bool = False, seed: int = 7, cycles: int = 300, sendlat: float = 25.0) -> str:
    rnd = random.Random(seed)
    ev: list[tuple[int, str]] = []

    def at(us: float, text: str) -> None:
        ev.append((START + int(us * 1000), text))

    def th(us, state, pid, tid=1):
        at(us, f"THREAD :TH{state} pid:{pid} tid:{tid}")

    at(0, "CONTROL :TIME msb:0x00000000, lsb(offset):0x%08x" % START)
    for pid, name in ((4100, "ctrl"), (4101, "logger"), (4102, "telem"), (4103, "client"), (4104, "server")):
        at(0.1, f"PROCESS :PROCCREATE_NAME\n ppid:1\n pid:{pid}\n name:/tmp/{name}")
        th(0.2, "CREATE", pid)
    for k in range(cycles):
        T = 50.0 + k * 1000.0 + rnd.uniform(-0.5, 0.5)
        lat = rnd.uniform(2.0, 6.0)
        th(T, "READY", 4100)
        th(T + lat, "RUNNING", 4100)
        at(T + lat + 0.3, "USREVENT :EVENT id:1")
        t = T + lat + rnd.uniform(90, 110)
        if k % 10 == 3:  # logger holds the mutex
            th(t, "MUTEX", 4100)
            if no_pi:
                th(t + 1, "RUNNING", 4102)  # telem (prio 30) preempts logger (prio 10)
                t2 = t + 1 + rnd.uniform(600, 750)
                th(t2, "NANOSLEEP", 4102)
                th(t2 + 0.5, "RUNNING", 4101)
                t = t2 + 40
            else:
                th(t + 1, "RUNNING", 4101)  # logger inherits prio 50 and finishes
                t = t + 41
                th(t, "READY", 4102)  # telem only gets the CPU after ctrl is done
            th(t, "READY", 4101)
            th(t + 0.5, "RUNNING", 4100)
            t += rnd.uniform(60, 80)
        at(t, "USREVENT :EVENT id:2")
        th(t + 0.2, "NANOSLEEP", 4100)
        if k % 10 == 3:  # logger finishes its own work, then sleeps
            th(t + 0.3, "RUNNING", 4101)
            th(t + 0.35, "NANOSLEEP", 4101)
            t += 0.4
        if k % 10 == 3 and not no_pi:
            th(t + 0.4, "RUNNING", 4102)
            th(t + 0.4 + rnd.uniform(600, 750), "NANOSLEEP", 4102)
        if k % 5 == 0:
            s = T + 400
            th(s, "RUNNING", 4103)
            at(s + 0.2, "KER_CALL :MSG_SENDV/11 coid:0x40000003 msg:0x0")
            th(s + 0.5, "SEND", 4103)
            th(s + 0.8, "RUNNING", 4104)
            r = rnd.uniform(sendlat * 0.8, sendlat * 1.2)
            th(s + r - 0.5, "RECEIVE", 4104)
            th(s + r - 0.3, "RUNNING", 4103)
            at(s + r, "KER_EXIT :MSG_SENDV/11 status:0x0")
            th(s + r + 1, "NANOSLEEP", 4103)
    ev.sort(key=lambda x: x[0])
    out = ["TRACEPRINTER version 1.02", " -- HEADER FILE INFORMATION -- ",
           "TRACE_FILE_NAME:: synthetic (tests/gen_fixture.py)", "TRACE_LITTLE_ENDIAN:: TRUE",
           "TRACE_ENCODING:: 16 byte events", f"TRACE_CYCLES_PER_SEC:: {HZ}", "TRACE_CPU_NUM:: 1",
           "TRACE_SYSNAME:: QNX", "TRACE_SYS_RELEASE:: 8.0.0 (synthetic)", "TRACE_MACHINE:: x86_64",
           " -- KERNEL EVENTS -- "]
    for cyc, text in ev:
        out.append(f"t:0x{cyc & 0xFFFFFFFF:08x} CPU:00 {text}")
    return "\n".join(out) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-pi", action="store_true")
    ap.add_argument("--sendlat", type=float, default=25.0)
    ap.add_argument("-o", required=True)
    a = ap.parse_args()
    with open(a.o, "w") as fh:
        fh.write(gen(a.no_pi, sendlat=a.sendlat))


def gen_chain(no_pi: bool = False, cycles: int = 100, unlock_call: bool = True) -> str:
    """SYNTHETIC chain scenario in the QNX 8.0 traceprinter layout (priorities, wide-mode continuation lines).

    rtdemo --via-server: ctrl (pid 700 tid 2, prio 50) MsgSend()s to store (tid 7, prio 12) every 1 ms. The store
    takes a mutex that logger (tid 3, prio 10) holds every 10th cycle; telem (tid 4, prio 30) is woken meanwhile.
    PI: the logger inherits 50 and finishes first. no_pi: telem runs while ctrl -REPLY-> store -MUTEX-> logger waits.
    """
    ev: list[tuple[int, str]] = []
    P = 700

    def at(us: float, text: str) -> None:
        ev.append((START + int(us * 1000), text))

    def th(us, state, tid, prio):
        at(us, f"THREAD          :TH{state:<14} pid:{P} tid:{tid} priority:{prio} policy:1")

    at(0, "CONTROL         :TIME               msb:0x00000000 lsb(offset):0x%08x" % START)
    at(0.1, f"PROCESS         :PROCCREATE_NAME\n                      ppid:1\n                       pid:{P}\n"
            "                      name:/data/opt/rtdemo")
    for k in range(cycles):
        T = 100.0 + k * 1000.0
        hold = k % 10 == 3
        if hold:  # logger took the lock just before ctrl wakes
            th(T - 20, "RUNNING", 3, 10)
        th(T, "READY", 2, 50)
        th(T + 2, "RUNNING", 2, 50)
        at(T + 3, "USREVENT        :EVENT:1           , d0:0x%08x d1:0x00000000" % k)
        at(T + 50, "KER_CALL        :MSG_SENDV/11      \n                      coid:0x40000001")
        at(T + 50.5, f"COMM            :SND_MESSAGE        rcvid:0x00000002 pid:{P}")
        th(T + 51, "REPLY", 2, 50)
        th(T + 51.5, "RUNNING", 7, 50)
        at(T + 52, f"KER_EXIT        :MSG_RECEIVEV/14   \n                     rcvid:0x00000002\n"
                   f"                 info->pid:{P}\n                 info->tid:2")
        t = T + 53
        if hold:
            at(t, "KER_CALL        :SYNC_MUTEX_LOCK/80")
            th(t + 0.5, "MUTEX", 7, 50)
            if no_pi:
                th(t + 0.6, "READY", 3, 10)
                th(t + 1, "RUNNING", 4, 30)  # telem preempts the low-priority holder
                t2 = t + 1 + 600
                th(t2, "SEM", 4, 30)
                th(t2 + 0.5, "RUNNING", 3, 10)
            else:
                th(t + 0.6, "READY", 3, 50)  # holder inherits ctrl's priority through the store
                th(t + 0.7, "READY", 4, 30)
                th(t + 1, "RUNNING", 3, 50)
                t2 = t + 1
            t = t2 + 40
            if unlock_call:
                at(t, "KER_CALL        :SYNC_MUTEX_UNLOCK/81")
            th(t + 0.5, "READY", 7, 50)
            th(t + 0.6, "READY", 3, 10)
            th(t + 1, "RUNNING", 7, 50)
            at(t + 2, "KER_EXIT        :SYNC_MUTEX_LOCK/80 ret_val:0 empty:0x00000000")
            t += 2
        at(t + 20, "KER_CALL        :MSG_REPLYV/15     \n                     rcvid:0x00000002")
        th(t + 20.5, "READY", 2, 50)
        th(t + 21, "RECEIVE", 7, 12)
        th(t + 21.5, "RUNNING", 2, 50)
        at(t + 22, "KER_EXIT        :MSG_SENDV/11      ")
        at(t + 23, "USREVENT        :EVENT:2           , d0:0x%08x d1:0x00000000" % k)
        th(t + 24, "NANOSLEEP", 2, 50)
        if hold:
            th(t + 25, "RUNNING", 3, 10)
            th(t + 30, "NANOSLEEP", 3, 10)
            if not no_pi:
                th(t + 31, "RUNNING", 4, 30)
                th(t + 631, "SEM", 4, 30)
    ev.sort(key=lambda x: x[0])
    out = ["TRACEPRINTER version 1.02", " -- HEADER FILE INFORMATION -- ",
           "       TRACE_FILE_NAME:: synthetic (tests/gen_fixture.py gen_chain)",
           f"  TRACE_CYCLES_PER_SEC:: {HZ}", "         TRACE_CPU_NUM:: 1", "         TRACE_SYSNAME:: QNX",
           "     TRACE_SYS_RELEASE:: 8.0.0 (synthetic)", " -- KERNEL EVENTS -- "]
    for cyc, text in ev:
        out.append(f"t:0x{cyc:09x} CPU:00 {text}")
    return "\n".join(out) + "\n"

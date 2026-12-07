"""Timing metrics computed from a parsed QNX kernel trace.

All metrics come from kernel events, so the code under test needs no changes, except
for `periodic` loops, which are marked by a user event the app emits each cycle
(TraceEvent(_NTO_TRACE_INSERTUSRSTREVENT, id, "tick") or similar).
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

from .trace import Trace, thread_states


@dataclass
class Stats:
    n: int
    min: float
    p50: float
    p99: float
    max: float
    mean: float

    @staticmethod
    def of(xs: list[float]) -> "Stats | None":
        if not xs:
            return None
        s = sorted(xs)

        def pct(p: float) -> float:
            k = max(0, min(len(s) - 1, math.ceil(p * len(s)) - 1))
            return s[k]

        return Stats(len(s), s[0], pct(0.50), pct(0.99), s[-1], sum(s) / len(s))

    def as_dict(self) -> dict:
        return {k: round(v, 3) if isinstance(v, float) else v for k, v in self.__dict__.items()}


@dataclass
class ThreadSel:
    """Selects a thread by process name (or pid) and tid."""
    label: str
    proc: str | None = None
    pid: int | None = None
    tid: int = 1
    prio: int | None = None
    holder: bool = False  # shares the victim's mutex (expected to run while the victim waits)

    def matches(self, trace: Trace, pt: tuple[int, int]) -> bool:
        if pt[1] != self.tid:
            return False
        if self.pid is not None:
            return pt[0] == self.pid
        return self.proc is not None and pt == self.resolve(trace)

    def resolve(self, trace: Trace) -> tuple[int, int] | None:
        """The (pid, tid) this selector names. Several processes may run the same program (two mosquitto_sub
        clients): then `prio` picks the one whose thread `tid` runs at that priority (the one it is seen at most). If that still leaves
        more than one, or none, nothing is selected (the check errors), never an arbitrary one of them."""
        if self.pid is not None:
            return (self.pid, self.tid)
        cached = self.__dict__.get("_resolved")
        if cached is not None and cached[0] is trace:
            return cached[1]
        pids = [pid for pid, nm in trace.proc_names.items() if nm == self.proc]
        if len(pids) > 1:
            seen: dict[int, dict[int, int]] = {}
            if self.prio is not None:
                want = {(p, self.tid) for p in pids}
                for e in trace.events:
                    if e.cls == "THREAD" and "priority" in e.params:
                        pt = e.pid_tid()
                        if pt in want:
                            try:
                                pr = int(e.params["priority"], 0)
                            except ValueError:
                                continue
                            n = seen.setdefault(pt[0], {})
                            n[pr] = n.get(pr, 0) + 1
            # a new process's first thread starts at its spawner's priority and takes its own a moment later:
            # the priority a thread is seen at most often is its own
            pids = [p for p in pids if seen.get(p) and max(seen[p], key=seen[p].get) == self.prio]
        out = (pids[0], self.tid) if len(pids) == 1 else None
        self.__dict__["_resolved"] = (trace, out)
        return out


@dataclass
class Result:
    metrics: dict[str, dict] = field(default_factory=dict)
    intervals: dict[str, list[tuple[float, float]]] = field(default_factory=dict)  # for the report
    notes: list[str] = field(default_factory=list)


def sched_latency(trace: Trace, sel: ThreadSel) -> tuple[Stats | None, list[tuple[float, float]]]:
    """READY -> RUNNING delay of one thread, in microseconds.

    Once the thread is DEAD (or DESTROY), the kernel may still make it READY and RUNNING while it tears the process
    down (seen on QNX 8.0 when the process exits): that is no wake-up of the thread, so states are ignored from its
    death until a CREATE reuses the tid."""
    ready_at: int | None = None
    dead = False
    xs: list[float] = []
    spans: list[tuple[float, float]] = []
    for e, pt, st in thread_states(trace):
        if not sel.matches(trace, pt):
            continue
        if st in ("DEAD", "DESTROY", "CREATE"):
            dead, ready_at = st != "CREATE", None
            continue
        if dead:
            continue
        if st == "READY":
            ready_at = e.cycles if ready_at is None else ready_at
        elif st == "RUNNING":
            if ready_at is not None:
                xs.append(trace.us(e.cycles - ready_at))
                spans.append((trace.us(ready_at - trace.t0), trace.us(e.cycles - trace.t0)))
            ready_at = None
        else:
            ready_at = None
    return Stats.of(xs), spans


def kernel_call_time(trace: Trace, sel: ThreadSel, call: str) -> Stats | None:
    """KER_CALL -> KER_EXIT duration of one kernel call (e.g. MSG_SENDV) on one thread, us.

    For MsgSend this is the full client round trip: send, server work, reply.
    """
    open_at: dict[tuple[int, int], int] = {}
    xs: list[float] = []
    last_pt: dict[int, tuple[int, int]] = {}  # cpu -> thread running there
    for e in trace.events:
        if e.cls == "THREAD" and e.name == "THRUNNING":
            pt = e.pid_tid()
            if pt:
                last_pt[e.cpu] = pt
            continue
        if e.cls not in ("KER_CALL", "KER_EXIT") or e.name != call:
            continue
        pt = e.pid_tid() or last_pt.get(e.cpu)
        if not pt or not sel.matches(trace, pt):
            continue
        if e.cls == "KER_CALL":
            open_at[pt] = e.cycles
        elif pt in open_at:
            xs.append(trace.us(e.cycles - open_at.pop(pt)))
    return Stats.of(xs)


def periodic(trace: Trace, event_id: str, period_us: float, deadline_us: float | None = None,
             done_id: str | None = None) -> tuple[dict, list[tuple[float, float]]]:
    """Release jitter of a periodic loop marked by user event `event_id` each cycle.

    With `done_id` (a second user event at the end of the work), response time and
    deadline misses are measured too.
    """
    ticks: list[int] = []
    dones: list[int] = []
    for e in trace.events:
        if e.cls != "USREVENT":
            continue
        eid = e.params.get("id", e.name)
        if eid == event_id:
            ticks.append(e.cycles)
        elif done_id is not None and eid == done_id:
            dones.append(e.cycles)
    periods = [trace.us(b - a) for a, b in zip(ticks, ticks[1:])]
    jitter = [abs(p - period_us) for p in periods]
    out: dict = {"cycles": len(ticks)}
    s = Stats.of(jitter)
    if s:
        out["jitter_us"] = s.as_dict()
    misses: list[tuple[float, float]] = []
    if done_id is not None:
        resp: list[float] = []
        j = 0
        for i, t in enumerate(ticks):
            nxt = ticks[i + 1] if i + 1 < len(ticks) else None
            while j < len(dones) and dones[j] < t:
                j += 1
            if j < len(dones) and (nxt is None or dones[j] < nxt):
                r = trace.us(dones[j] - t)
                resp.append(r)
                if deadline_us is not None and r > deadline_us:
                    misses.append((trace.us(t - trace.t0), trace.us(dones[j] - trace.t0)))
            elif nxt is not None:
                resp.append(trace.us(nxt - t))  # never finished within its period
                misses.append((trace.us(t - trace.t0), trace.us(nxt - trace.t0)))
        rs = Stats.of(resp)
        if rs:
            out["response_us"] = rs.as_dict()
        out["deadline_misses"] = len(misses)
    return out, misses


def inversion(trace: Trace, victim: ThreadSel, others: list[ThreadSel]) -> tuple[dict, list[tuple[float, float]]]:
    """Priority inversion windows.

    A window is time during which `victim` is blocked on a mutex (THMUTEX) while some
    thread of known lower priority that does NOT share the mutex (holder=False) is RUNNING.
    The holder running is expected (it is finishing the critical section); an unrelated
    medium-priority thread running instead is the classic unbounded inversion that
    priority inheritance (PTHREAD_PRIO_INHERIT, the QNX default) prevents.
    """
    if victim.prio is None:
        raise ValueError("inversion: the victim needs a prio")
    vpt = victim.resolve(trace)
    if vpt is None:
        raise KeyError(f"victim thread {victim.label!r} not in trace")   # fail closed: an absent victim is no pass
    intruders = set()
    for o in others:
        pt = o.resolve(trace)
        if pt and pt != vpt and not o.holder and o.prio is not None and o.prio < victim.prio:
            intruders.add(pt)
    running: dict[int, tuple[int, int]] = {}
    blocked = False
    windows: list[tuple[float, float]] = []
    open_w: float | None = None
    for e, pt, st in thread_states(trace):
        t = trace.us(e.cycles - trace.t0)
        if st == "RUNNING":
            running[e.cpu] = pt
        elif running.get(e.cpu) == pt:
            running.pop(e.cpu, None)
        if pt == vpt:
            blocked = st == "MUTEX"
        inv = blocked and any(r in intruders for r in running.values())
        if inv and open_w is None:
            open_w = t
        elif not inv and open_w is not None:
            windows.append((open_w, t))
            open_w = None
    if open_w is not None:
        windows.append((open_w, trace.us(trace.events[-1].cycles - trace.t0)))
    durs = [b - a for a, b in windows]
    out: dict = {"windows": len(windows), "total_us": round(sum(durs), 3)}
    s = Stats.of(durs)
    if s:
        out["window_us"] = s.as_dict()
    return out, windows


# ---------------------------------------------------------------------------------------------
# Blocking chains: priority inversion that hides behind a server.
#
# On QNX a high-priority thread rarely waits on a mutex directly. It usually waits in MsgSend()
# (REPLY-blocked) on a server, and that server may itself wait on a mutex held by someone else.
# QNX boosts the server to the client's priority when it receives the message, and a priority-
# inheriting mutex boosts the holder. If either link is missing, a medium-priority thread that has
# nothing to do with the chain runs while the work the high-priority thread waits for sits READY.
#
# blocking_chain() rebuilds the chain from the kernel trace alone:
#   REPLY edge  client -> server thread, from the server's KER_EXIT MSG_RECEIVEV (info->pid/info->tid)
#   MUTEX edge  waiter -> holder, found when the waiter is made READY by a thread inside
#               SyncMutexUnlock (KER_CALL SYNC_MUTEX_UNLOCK) on the same CPU
#   priorities  from the trace's own THREAD events (the effective priority at that moment)
# An inversion window is time during which the victim is blocked, the thread at the end of its
# chain is READY (it could do the work) and a thread outside the chain with a LOWER priority than
# the victim, but not lower than the chain end, is RUNNING. Correct priority inheritance makes such a
# window impossible. (A thread below the chain end running while the end is READY is dispatch latency,
# not a design fault: the end outranks it and gets the CPU as soon as the kernel switches.)
# The thread that has just made the chain end READY (e.g. the holder inside SyncMutexUnlock) is not
# counted while it finishes that kernel call, for at most WAKER_GRACE_US: the kernel trace shows the
# wake-up a few microseconds before the context switch.
# ---------------------------------------------------------------------------------------------

_CHAIN_EDGES = ("MUTEX", "REPLY", "MQ_RECEIVE", "MQ_SEND")
_EDGE_WORD = {"MUTEX": "MUTEX", "REPLY": "REPLY", "MQ_RECEIVE": "MQ", "MQ_SEND": "MQ"}
WAKER_GRACE_US = 200.0


def _running_pt(e, running: dict[int, tuple[int, int]]) -> tuple[int, int] | None:
    return e.pid_tid() or running.get(e.cpu)


def _mutex_holders(trace: Trace) -> dict[tuple[tuple[int, int], int], tuple[int, int]]:
    """(waiter, cycles when its MUTEX wait began) -> the thread that released the mutex to it."""
    running: dict[int, tuple[int, int]] = {}
    last_call: dict[tuple[int, int], str] = {}
    state: dict[tuple[int, int], tuple[str, int]] = {}
    out: dict[tuple[tuple[int, int], int], tuple[int, int]] = {}
    for e in trace.events:
        if e.cls == "KER_CALL":
            pt = _running_pt(e, running)
            if pt:
                last_call[pt] = e.name
            continue
        if e.cls != "THREAD" or not e.name.startswith("TH"):
            continue
        pt = e.pid_tid()
        if not pt:
            continue
        st = e.name[2:]
        prev = state.get(pt)
        if prev and prev[0] == "MUTEX" and st != "MUTEX":
            rel = running.get(e.cpu)
            if rel and rel != pt and last_call.get(rel, "").startswith("SYNC_MUTEX_UNLOCK"):
                out[(pt, prev[1])] = rel
        if not prev or prev[0] != st:
            state[pt] = (st, e.cycles)
        if st == "RUNNING":
            running[e.cpu] = pt
        elif running.get(e.cpu) == pt:
            running.pop(e.cpu, None)
    return out


def blocking_chain(trace: Trace, victim: ThreadSel, labels: dict[tuple[int, int], str] | None = None
                   ) -> tuple[dict, list[tuple[float, float]]]:
    """Inversion windows of `victim`, following REPLY, MUTEX and message-queue edges through any number of threads."""
    vpt = victim.resolve(trace)
    if vpt is None:
        raise KeyError(f"victim thread {victim.label!r} not in trace")
    labels = labels or {}
    holders = _mutex_holders(trace)
    running: dict[int, tuple[int, int]] = {}
    state: dict[tuple[int, int], tuple[str, int]] = {}
    prio: dict[tuple[int, int], int] = {}
    served_by: dict[tuple[int, int], tuple[int, int]] = {}
    by_rcvid: dict[tuple[int, int], tuple[int, int]] = {}
    woke_by: dict[tuple[int, int], tuple[tuple[int, int], int]] = {}  # thread -> (who made it READY, when)
    pending_send: tuple[tuple[int, int], int] | None = None           # (client, server pid) of a MsgSend() just logged
    grace = int(WAKER_GRACE_US * trace.cycles_per_sec / 1_000_000)
    vprio = victim.prio
    windows: list[tuple[float, float]] = []
    chains: list[str] = []
    who: list[str] = []
    open_w: float | None = None
    open_desc = open_who = ""
    edges_seen = {"REPLY": 0, "MUTEX": 0, "MQ": 0}
    # POSIX message queues (QNX 8.0 kernel queues): MSG_QUEUE_SEND / MSG_QUEUE_RECEIVE log the queue descriptor (`fd`),
    # which names one queue inside one process. A thread waiting to receive on (pid, fd) waits for the threads of that
    # process that have already sent on that fd (a sender blocked on a full queue, for those that have received from
    # it). Only threads seen using the queue BEFORE the wait count: a thread that has not written yet (still starting
    # up) is not taken for the writer. A queue shared with another process is opened through the mqueue server under
    # another descriptor there: those waits are counted (mq_waits - mq_waits_followed), not followed.
    mq_writers: dict[tuple[int, int], set] = {}
    mq_readers: dict[tuple[int, int], set] = {}
    mq_fd: dict[tuple[int, int], int] = {}       # thread -> queue fd of its latest MSG_QUEUE_* call
    mq_waits = mq_followed = 0                   # victim waits on a queue; of them, waits with a known peer
    blocked_us = 0.0
    blocked_at: float | None = None
    waits = 0                                    # victim blocked on a REPLY / MUTEX / queue edge
    followed: dict[str, int] = {}                # of them, waits with a known next thread, by its process
    wait_followed = False

    def name(pt: tuple[int, int]) -> str:
        nm = labels.get(pt) or f"{trace.proc_names.get(pt[0], pt[0])}/t{pt[1]}"
        return f"{nm}({prio.get(pt, '?')})"

    def chain() -> tuple[list[tuple[int, int]], list[str]]:
        path, kinds = [vpt], []
        node = vpt
        for _ in range(16):
            st = state.get(node, ("", 0))
            if st[0] == "MUTEX":
                nxt = holders.get((node, st[1]))
            elif st[0] == "REPLY":
                nxt = served_by.get(node)
            elif st[0] in ("MQ_RECEIVE", "MQ_SEND"):
                peers = (mq_writers if st[0] == "MQ_RECEIVE" else mq_readers).get((node[0], mq_fd.get(node, -1)), set())
                peers = [p for p in sorted(peers) if p not in path]
                # any peer could end the wait: follow one that is READY (it could do the work), else the first
                ready = [p for p in peers if state.get(p, ("",))[0] == "READY"]
                nxt = (ready or peers or [None])[0]
            else:
                break
            if nxt is None or nxt in path:
                break
            path.append(nxt)
            kinds.append(_EDGE_WORD[st[0]])
            node = nxt
        return path, kinds

    for e in trace.events:
        t = trace.us(e.cycles - trace.t0)
        if e.cls == "KER_EXIT" and e.name.startswith("MSG_RECEIVEV"):
            srv = _running_pt(e, running)
            try:
                cl = (int(e.params["info->pid"], 0), int(e.params["info->tid"], 0))
            except (KeyError, ValueError):
                cl = None
            if srv and cl and cl[0] > 0:
                served_by[cl] = srv
            continue
        if e.cls == "COMM" and e.name in ("SND_MESSAGE", "REC_MESSAGE"):
            # MsgReceive() with info == NULL logs info->pid 0: pair the message by (server pid, rcvid) instead
            cur = running.get(e.cpu)
            try:
                key = (int(e.params["pid"], 0), int(e.params["rcvid"], 0))
            except (KeyError, ValueError):
                continue
            if cur and e.name == "SND_MESSAGE":
                by_rcvid[key] = cur
                # a new call: the thread that served the client's last one no longer works for it. If a server
                # thread was waiting in MsgReceive(), the kernel makes it READY next: that thread has this message.
                served_by.pop(cur, None)
                pending_send = (cur, key[0])
            elif cur and key in by_rcvid:
                served_by[by_rcvid.pop(key)] = cur
            continue
        if e.cls == "KER_CALL" and e.name.startswith(("MSG_RECEIVEV", "MSG_RECEIVEPULSEV")):
            # a server thread back in MsgReceive() without replying has deferred the reply: whichever thread
            # replies later, this one no longer works for those clients (io-sock does this for every blocking
            # recv/poll). Their waits have no known owner until the reply comes.
            srv = running.get(e.cpu)
            if srv:
                for cl in [c for c, s in served_by.items() if s == srv]:
                    del served_by[cl]
            continue
        if e.cls == "KER_CALL" and e.name.startswith("MSG_QUEUE_") and "fd" in e.params:
            cur = running.get(e.cpu)
            if cur:
                try:
                    mq_fd[cur] = fd = int(e.params["fd"], 0)
                except ValueError:
                    continue
                table = mq_writers if e.name.startswith("MSG_QUEUE_SEND") else mq_readers
                if e.name.startswith(("MSG_QUEUE_SEND", "MSG_QUEUE_RECEIVE")):
                    table.setdefault((cur[0], fd), set()).add(cur)
            continue
        if e.cls != "THREAD" or not e.name.startswith("TH"):
            continue
        pt = e.pid_tid()
        if not pt:
            continue
        st = e.name[2:]
        if pending_send is not None and not (pt == pending_send[0] and st in ("SEND", "REPLY")):
            # the first other thread to move: a server thread leaving RECEIVE (made READY, or run at once) has it
            if st in ("READY", "RUNNING") and pt[0] == pending_send[1] and state.get(pt, ("",))[0] == "RECEIVE":
                served_by[pending_send[0]] = pt
            pending_send = None
        if pt == vpt and st in ("MQ_RECEIVE", "MQ_SEND") and state.get(pt, ("",))[0] != st:
            mq_waits += 1
            table = mq_writers if st == "MQ_RECEIVE" else mq_readers
            if table.get((pt[0], mq_fd.get(pt, -1)), set()) - {pt}:
                mq_followed += 1
        if "priority" in e.params:
            try:
                prio[pt] = int(e.params["priority"], 0)
            except ValueError:
                pass
        prev = state.get(pt)
        if st == "READY" and (not prev or prev[0] != "READY") and running.get(e.cpu) not in (None, pt):
            woke_by[pt] = (running[e.cpu], e.cycles)
        if not prev or prev[0] != st:
            state[pt] = (st, e.cycles)
        if st == "RUNNING":
            running[e.cpu] = pt
        elif running.get(e.cpu) == pt:
            running.pop(e.cpu, None)
        if pt == vpt and st in _CHAIN_EDGES and prev and prev[0] != st:
            vprio = prio.get(vpt, victim.prio)
        if pt == vpt and st in _CHAIN_EDGES and (not prev or prev[0] != st):
            waits += 1
            wait_followed = False
        vblocked = state.get(vpt, ("",))[0] in _CHAIN_EDGES
        if vblocked and blocked_at is None:
            blocked_at = t
        elif not vblocked and blocked_at is not None:
            blocked_us += t - blocked_at
            blocked_at = None
        inv = False
        if vblocked and vprio is not None:
            path, kinds = chain()
            if len(path) > 1 and not wait_followed:   # this wait has a known next thread: say where it led
                wait_followed = True
                nm = trace.proc_names.get(path[1][0], str(path[1][0]))
                followed[nm] = followed.get(nm, 0) + 1
            end = path[-1]
            if len(path) > 1 and state.get(end, ("",))[0] == "READY":
                wk = woke_by.get(end)
                endp = prio.get(end, 0)
                # the intruder must outrank (or tie) the chain end: only then is the end kept off the CPU by design.
                # A lower-priority thread running while a higher one is READY is the kernel's dispatch latency (an
                # interrupt being finished, emulation), which no priority scheme in the program can prevent.
                intruders = [r for r in running.values()
                             if r not in path and endp <= prio.get(r, vprio) < vprio
                             and not (wk and r == wk[0] and state[r][1] <= wk[1] and e.cycles - wk[1] <= grace)]
                if intruders:
                    inv = True
                    if open_w is None:
                        for k in kinds:
                            edges_seen[k] += 1
                        hops = "".join(f"{name(a)} -{k}-> " for a, k in zip(path, kinds))
                        open_who = name(intruders[0])
                        open_desc = f"{hops}{name(end)} READY while {open_who} ran"
        if inv and open_w is None:
            open_w = t
        elif not inv and open_w is not None:
            windows.append((open_w, t))
            chains.append(open_desc)
            who.append(open_who)
            open_w = None
    if open_w is not None:
        windows.append((open_w, trace.us(trace.events[-1].cycles - trace.t0)))
        chains.append(open_desc)
        who.append(open_who)
    durs = [b - a for a, b in windows]
    out: dict = {"windows": len(windows), "total_us": round(sum(durs), 3),
                 "victim_blocked_us": round(blocked_us, 3), "mutex_holders_found": len(holders),
                 "reply_edges": len(served_by), "mq_waits": mq_waits, "mq_waits_followed": mq_followed,
                 "victim_waits": waits, "victim_waits_followed": sum(followed.values()),
                 "followed_to": dict(sorted(followed.items(), key=lambda kv: -kv[1])[:5])}
    if windows:
        i = max(range(len(durs)), key=durs.__getitem__)
        out["longest_us"] = round(durs[i], 3)
        out["longest_chain"] = chains[i]
        out["via_server_windows"] = sum(1 for c in chains if "-REPLY->" in c)
        ran: dict[str, float] = {}
        for w, dur in zip(who, durs):
            ran[w] = ran.get(w, 0.0) + dur
        out["ran_instead_us"] = {k: round(v, 1) for k, v in sorted(ran.items(), key=lambda kv: -kv[1])[:5]}
        byproc: dict[str, list] = {}             # the same, per process (or label): [windows, us]
        for w, dur in zip(who, durs):
            k = w.split("/t")[0].split("(")[0]
            byproc.setdefault(k, [0, 0.0])
            byproc[k][0] += 1
            byproc[k][1] += dur
        out["ran_instead_by_process"] = {k: {"windows": n, "us": round(us, 1)}
                                         for k, (n, us) in sorted(byproc.items(), key=lambda kv: -kv[1][1])}
    return out, windows


# ---------------------------------------------------------------------------------------------
# Send/Reply deadlocks: a set of threads that wait only on each other through MsgSend().
#
# On QNX a client that calls MsgSend() is SEND-blocked until a server thread receives the message, then
# REPLY-blocked until the server replies. If server A sends to server B while B sends to A (or a longer ring),
# every thread in the ring waits forever, and nothing in the kernel breaks it.
#
# send_reply_deadlock() rebuilds the wait-for graph from the trace alone, for every process at once:
#   REPLY edge  client -> the thread that received its message (KER_EXIT MSG_RECEIVEV info->pid/tid) and any
#               other thread of that server seen receiving on the same channel (any of them could reply)
#   SEND edge   client -> the threads that receive on the channel it sent to (MSG_SENDV coid, mapped to the
#               server's pid/chid through CONNECT_ATTACH, and through dup2() copies of a connection, which
#               ConnectAttach() logs with _NTO_COF_DUP2); if that channel was never seen, every thread of the
#               server process (COMM SND_MESSAGE names it)
#   MUTEX edge  a thread blocked in SyncMutexLock() -> the mutex's owner. The kernel logs the mutex's owner word with
#               the SYNC_MUTEX_LOCK call; its low 16 bits are the owner's tid (same process). The decode is checked
#               against every SYNC_MUTEX_UNLOCK in the trace (the unlocking thread must be the owner it names); on any
#               mismatch mutex edges are not used. The edge is taken only from the waiting thread's own lock call,
#               never from an older one (a thread re-taking a mutex after a condvar wait has no known owner: no edge).
#               So AB-BA lock-order deadlocks, and rings that mix mutexes and messages, are found too.
# A thread is deadlocked when it is SEND-, REPLY- or MUTEX-blocked and every thread it waits for is deadlocked too (the
# largest such set: a fixpoint). Only threads blocked in SEND/REPLY can be in it, so a server that is waiting in
# MsgReceive() (it will reply later) never makes its clients look deadlocked. No configuration is needed.
# ---------------------------------------------------------------------------------------------

_WAIT_STATES = ("SEND", "REPLY", "MUTEX")


def _owner_word_check(trace: Trace) -> tuple[int, int]:
    """(matches, mismatches): SYNC_MUTEX_UNLOCK calls whose owner word's low 16 bits are the unlocking thread's tid.

    An unlock the kernel refused (its KER_EXIT returns -1: e.g. a thread unlocking a mutex another thread holds, which
    rt-tests ptsematest does thousands of times) names the real owner, not the caller, and is not counted."""
    refused: set[int] = set()
    last_call: dict[int, int] = {}
    for i, e in enumerate(trace.events):
        if e.name.startswith("SYNC_MUTEX_UNLOCK"):
            if e.cls == "KER_CALL":
                last_call[e.cpu] = i
            elif e.cls == "KER_EXIT" and e.cpu in last_call:
                if e.params.get("ret_val", "").rstrip(",").strip() == "-1":
                    refused.add(last_call[e.cpu])
                del last_call[e.cpu]
    running: dict[int, tuple[int, int]] = {}
    ok = bad = 0
    for i, e in enumerate(trace.events):
        if i in refused:
            continue
        if e.cls == "THREAD" and e.name == "THRUNNING":
            pt = e.pid_tid()
            if pt:
                running[e.cpu] = pt
        elif e.cls == "KER_CALL" and e.name.startswith("SYNC_MUTEX_UNLOCK"):
            pt = running.get(e.cpu)
            try:
                word = int(e.params.get("owner", "-1"), 0) & 0xFFFFFFFF
            except ValueError:
                continue
            if pt and word != 0xFFFFFFFF and word & 0xFFFF:
                if word & 0xFFFF == pt[1]:
                    ok += 1
                else:
                    bad += 1
    return ok, bad


def _hexint(v: str) -> int:
    return int(v.split("(")[0], 0)


_NTO_COF_DUP2 = 0x8000   # ConnectAttach() flag (<sys/neutrino.h>, QNX 8.0): duplicate connection `chid` (dup2)


def send_reply_deadlock(trace: Trace, proc: str | None = None, min_us: float = 0.0) -> tuple[dict, list[tuple[float, float]]]:
    running: dict[int, tuple[int, int]] = {}
    state: dict[tuple[int, int], str] = {}
    threads_of: dict[int, set[tuple[int, int]]] = {}
    coid_map: dict[tuple[int, int], tuple[int, int]] = {}      # (client pid, coid) -> (server pid, chid)
    pending_attach: dict[tuple[int, int], tuple[int, int]] = {}  # thread -> (server pid, chid) of its ConnectAttach
    receivers: dict[tuple[int, int], set[tuple[int, int]]] = {}  # (server pid, chid) -> threads seen receiving on it
    recv_chid: dict[tuple[int, int], int] = {}                 # thread -> chid of its current MsgReceive
    send_coid: dict[tuple[int, int], int] = {}                 # thread -> coid of its current MsgSend
    send_pid: dict[tuple[int, int], int] = {}                  # thread -> server pid (COMM SND_MESSAGE)
    served_by: dict[tuple[int, int], tuple[int, int]] = {}
    served_chan: dict[tuple[int, int], tuple[int, int]] = {}
    by_rcvid: dict[tuple[int, int], tuple[int, int]] = {}      # (server pid, rcvid) -> client, from COMM events
    paired = 0                                                 # messages followed from sender to receiver
    mutex_wait: dict[tuple[int, int], tuple[int, int]] = {}    # thread -> owner named by its current SyncMutexLock
    mutex_waits = 0                                            # MUTEX waits with a known owner
    owner_ok, owner_bad = _owner_word_check(trace)             # decode checked on every SYNC_MUTEX_UNLOCK
    use_mutex = owner_bad == 0
    blocked: set[tuple[int, int]] = set()
    windows: list[tuple[float, float]] = []
    cycles: list[str] = []
    open_at: float | None = None
    open_set: frozenset = frozenset()
    open_desc = ""
    pname = trace.proc_names

    def label(pt: tuple[int, int]) -> str:
        return f"{pname.get(pt[0], '?')}[{pt[0]}]/t{pt[1]}"

    def succ(pt: tuple[int, int]) -> set[tuple[int, int]]:
        st = state.get(pt)
        if st == "REPLY":
            out = set()
            if pt in served_by:
                out.add(served_by[pt])
            ch = served_chan.get(pt)
            if ch:
                out |= receivers.get(ch, set())
            return out
        if st == "MUTEX":
            ow = mutex_wait.get(pt)
            return {ow} if ow and use_mutex and ow in threads_of.get(ow[0], ()) else set()
        if st == "SEND":
            ch = coid_map.get((pt[0], send_coid.get(pt, -1)))
            if ch and receivers.get(ch):
                return set(receivers[ch])
            spid = ch[0] if ch else send_pid.get(pt)
            if spid is None:
                return set()
            return set(threads_of.get(spid, set()))
        return set()

    def deadlocked() -> frozenset:
        cand = {pt for pt in blocked if succ(pt)}
        changed = True
        while changed:
            changed = False
            for pt in list(cand):
                if not succ(pt) <= cand:
                    cand.discard(pt)
                    changed = True
        if proc is not None:
            keep = {pt for pt in cand if pname.get(pt[0]) == proc}
            if not keep:
                return frozenset()
        return frozenset(cand)

    def describe(s: frozenset) -> str:
        start = min(s)
        path, node = [start], start
        for _ in range(len(s) + 1):
            nxt = sorted(succ(node) & s)
            if not nxt:
                break
            node = nxt[0]
            if node in path:
                path = path[path.index(node):] + [node]
                break
            path.append(node)
        return " ".join(f"{label(a)} -{state.get(a, '?')}->" for a in path[:-1]) + f" {label(path[-1])}"

    for e in trace.events:
        t = trace.us(e.cycles - trace.t0)
        cls = e.cls
        if cls == "KER_CALL" or cls == "KER_EXIT":
            pt = _running_pt(e, running)
            if not pt:
                continue
            nm = e.name
            if cls == "KER_CALL":
                if nm.startswith("SYNC_MUTEX_LOCK") or nm.startswith("SYNC_MUTEX_UNLOCK"):
                    try:
                        word = int(e.params.get("owner", "-1"), 0) & 0xFFFFFFFF
                    except ValueError:
                        word = 0xFFFFFFFF
                    otid = word & 0xFFFF
                    if nm.startswith("SYNC_MUTEX_LOCK"):   # (an unlock changes nothing here)
                        if word != 0xFFFFFFFF and otid and otid != pt[1]:
                            mutex_wait[pt] = (pt[0], otid)
                        else:
                            mutex_wait.pop(pt, None)
                else:
                    mutex_wait.pop(pt, None)   # any other call: an old lock call no longer says who it waits for
            try:
                if cls == "KER_CALL":
                    if nm.startswith("CONNECT_ATTACH") and "pid" in e.params:
                        if _hexint(e.params.get("flags", "0")) & _NTO_COF_DUP2:
                            # dup2(): `chid` is the connection being duplicated (a shell's 2>&1), not a channel of
                            # this process; the new coid reaches whatever that one reaches
                            pending_attach[pt] = ("dup", _hexint(e.params.get("chid", "-1")))
                        else:
                            spid = _hexint(e.params["pid"]) or pt[0]
                            pending_attach[pt] = (spid, _hexint(e.params.get("chid", "-1")))
                    elif nm.startswith("MSG_SENDV") or nm.startswith("MSG_SENDVNC"):
                        if "coid" in e.params:
                            send_coid[pt] = _hexint(e.params["coid"])
                    elif nm.startswith("MSG_RECEIVEV") and "chid" in e.params:
                        recv_chid[pt] = _hexint(e.params["chid"])
                        receivers.setdefault((pt[0], recv_chid[pt]), set()).add(pt)
                else:
                    if nm.startswith("CONNECT_ATTACH") and pt in pending_attach and "coid" in e.params:
                        key, target = (pt[0], _hexint(e.params["coid"])), pending_attach.pop(pt)
                        if target[0] == "dup":
                            target = coid_map.get((pt[0], target[1]))
                        if target is None:
                            coid_map.pop(key, None)     # unknown: fall back to the server COMM SND_MESSAGE names
                        else:
                            coid_map[key] = target
                    elif nm.startswith("MSG_RECEIVEV") and _hexint(e.params.get("info->pid", "0")) > 0:
                        cl = (_hexint(e.params["info->pid"]), _hexint(e.params["info->tid"]))
                        served_by[cl] = pt
                        if pt in recv_chid:
                            served_chan[cl] = (pt[0], recv_chid[pt])
            except (KeyError, ValueError):
                pass
            continue
        if cls == "COMM":
            if e.name in ("SND_MESSAGE", "REC_MESSAGE") and "pid" in e.params and "rcvid" in e.params:
                pt = running.get(e.cpu)
                if pt:
                    try:
                        key = (_hexint(e.params["pid"]), _hexint(e.params["rcvid"]))
                    except ValueError:
                        continue
                    if e.name == "SND_MESSAGE":      # the running thread sends; the message gets rcvid in pid
                        send_pid[pt] = key[0]
                        by_rcvid[key] = pt
                    elif key in by_rcvid:            # the running thread received it: it owes the reply
                        cl = by_rcvid.pop(key)
                        paired += 1
                        served_by[cl] = pt
                        if pt in recv_chid:
                            served_chan[cl] = (pt[0], recv_chid[pt])
            continue
        if cls != "THREAD" or not e.name.startswith("TH"):
            continue
        pt = e.pid_tid()
        if not pt:
            continue
        st = e.name[2:]
        threads_of.setdefault(pt[0], set()).add(pt)
        if st == "DEAD":
            threads_of[pt[0]].discard(pt)
        state[pt] = st
        if st == "RUNNING":
            running[e.cpu] = pt
        elif running.get(e.cpu) == pt:
            running.pop(e.cpu, None)
        changed = False
        if st == "MUTEX" and pt in mutex_wait:
            mutex_waits += 1
        if st in _WAIT_STATES:
            blocked.add(pt)       # also SEND -> REPLY: the thread now waits on a different thread
            changed = True
        elif pt in blocked:
            blocked.discard(pt)
            changed = True
        if not changed:
            continue
        if open_at is not None and pt in open_set and st not in _WAIT_STATES:
            windows.append((open_at, t))
            cycles.append(open_desc)
            open_at, open_set = None, frozenset()
        if open_at is None and st in _WAIT_STATES:
            s = deadlocked()
            if s:
                open_at, open_set, open_desc = t, s, describe(s)
    end_t = trace.us(trace.events[-1].cycles - trace.t0) if trace.events else 0.0
    still = open_at is not None
    if still:
        windows.append((open_at, end_t))
        cycles.append(open_desc)
    keep = [(w, c) for w, c in zip(windows, cycles) if w[1] - w[0] >= min_us]
    windows = [w for w, _ in keep]
    durs = [b - a for a, b in windows]
    out: dict = {"deadlocks": len(windows), "total_us": round(sum(durs), 3),
                 "send_edges_mapped": len(coid_map), "reply_edges": len(served_by), "messages": paired,
                 "mutex_waits": mutex_waits, "owner_word_checked": owner_ok, "owner_word_mismatches": owner_bad,
                 "mutex_edges_used": use_mutex}
    if windows:
        i = max(range(len(durs)), key=durs.__getitem__)
        out["longest_us"] = round(durs[i], 3)
        out["cycle"] = keep[i][1]
        out["first_at_us"] = round(windows[0][0], 1)
        out["still_deadlocked_at_end"] = still and keep[-1][0][1] == end_t
    return out, windows


# ---------------------------------------------------------------------------------------------
# Interrupt-to-thread latency: from the kernel's INT_DELIVER for an interrupt to the handler thread running.
#
# The thread is attributed a wake-up when it goes READY while it was blocked, as part of the kernel's handling of an
# INT_DELIVER (of `intr`, or of any interrupt when none is given) on that CPU: after the thread blocked, at most
# `window_us` before, and with no other user thread run in between (only the kernel's own threads, pid 1).
# An overrun is the same interrupt firing again while the thread is still READY for the previous one: it has
# not even started on that interrupt, so the next one is merged into it or lost (a driver drops data).
# Latency is wall-clock (enforce it on hardware or under QEMU -icount); overruns count what happened, which
# holds under plain emulation too as long as the handler misses whole interrupt periods.
# ---------------------------------------------------------------------------------------------

def irq_latency(trace: Trace, sel: ThreadSel, intr: str | None = None, window_us: float = 2000.0,
                period_us: float | None = None) -> tuple[dict, list[tuple[float, float]]]:
    want = _hexint(intr) if intr else None
    win = int(window_us * trace.cycles_per_sec / 1_000_000)
    last_irq: dict[int, tuple[int, int]] = {}   # cpu -> (cycles, intr id)
    blocked_since: int | None = None
    pending: tuple[int, int] | None = None      # (irq cycles, intr id) the thread is READY for
    lat: list[float] = []
    spans: list[tuple[float, float]] = []
    overruns = 0
    delivered: list[int] = []
    timeline: list[tuple[int, str]] = []        # the handler thread's states
    seen_ids: dict[str, int] = {}
    for e in trace.events:
        if e.cls == "INTERRUPT" and e.name == "INT_DELIVER" and "intr_id" in e.params:
            try:
                iid = _hexint(e.params["intr_id"])
            except ValueError:
                continue
            if want is not None and iid != want:
                continue
            last_irq[e.cpu] = (e.cycles, iid)
            delivered.append(e.cycles)
            if pending is not None and pending[1] == iid:
                overruns += 1
            continue
        if e.cls != "THREAD" or not e.name.startswith("TH"):
            continue
        pt = e.pid_tid()
        if not pt:
            continue
        if e.name == "THRUNNING" and pt[0] != 1 and not sel.matches(trace, pt):
            last_irq.pop(e.cpu, None)           # a user thread ran: the kernel is done with that interrupt
        if not sel.matches(trace, pt):
            continue
        st = e.name[2:]
        timeline.append((e.cycles, st))
        if st == "READY":
            irq = last_irq.get(e.cpu)
            if pending is None and blocked_since is not None and irq and irq[0] >= blocked_since \
                    and e.cycles - irq[0] <= win:
                pending = irq
                seen_ids[hex(irq[1])] = seen_ids.get(hex(irq[1]), 0) + 1
        elif st == "RUNNING":
            if pending is not None:
                lat.append(trace.us(e.cycles - pending[0]))
                spans.append((trace.us(pending[0] - trace.t0), trace.us(e.cycles - trace.t0)))
            pending = None
            blocked_since = None
        else:
            if blocked_since is None:
                blocked_since = e.cycles
    s = Stats.of(lat)
    out: dict = {"wakeups": len(lat), "overruns": overruns, "intr_ids": seen_ids}
    if s:
        out["latency_us"] = s.as_dict()
    # A handler attached with InterruptAttachThread() keeps its interrupt masked until it calls InterruptWait()
    # again, so a starved handler does not see extra deliveries: periods of a periodic interrupt simply have
    # none. With `period_us` (a periodic source), `missed` counts them between the first and the last delivery.
    # A missed period is blamed on the handler only if, for the whole half-period either side of when the interrupt
    # was due, the handler was READY or RUNNING (still busy with, or waiting for the CPU for, an earlier one). A period that is simply absent while
    # the handler sat in its wait (e.g. an emulator dropping a timer tick) is counted apart, as `absent`.
    if want is not None and period_us and len(delivered) > 2 and timeline:
        import bisect
        gaps = [(a, b, trace.us(b - a)) for a, b in zip(delivered, delivered[1:])]
        per = period_us
        per_cyc = per * trace.cycles_per_sec / 1_000_000
        times = [c for c, _ in timeline]
        missed = absent = 0
        for a, _, g in gaps:
            for i in range(1, max(0, round(g / per) - 1) + 1):
                due = a + int(i * per_cyc)
                lo, hi = due - int(per_cyc / 2), due + int(per_cyc / 2)
                k = max(0, bisect.bisect_right(times, lo) - 1)
                states = [timeline[k][1]] + [st for c, st in timeline[k + 1:bisect.bisect_right(times, hi)]]
                if all(st in ("READY", "RUNNING") for st in states):   # never back in its wait around the due time
                    missed += 1
                    spans.append((trace.us(due - trace.t0), trace.us(due - trace.t0) + per))
                else:
                    absent += 1
        out["period_us"] = round(per, 3)
        out["missed"] = missed
        out["absent"] = absent
    return out, spans


# ---------------------------------------------------------------------------------------------
# Pulse backlog: pulses sent to a process faster than it receives them.
#
# Pulses are QNX's non-blocking notifications (timers, interrupts, other threads). The sender never waits, so a
# receiver that cannot keep up builds a queue in the kernel that grows without bound, and every queued pulse is
# handled later and later. The kernel trace logs each pulse sent (COMM SND_PULSE / SND_PULSE_EXE, with the
# receiving pid) and each pulse received (COMM REC_PULSE): the backlog is the running difference, per receiving
# process. Age is the time a pulse waited, matching sends and receives in order. queued_pct is the share of all
# pulses sent that are still queued when the trace ends: near 0 for a receiver that keeps up, whatever short
# bursts it had; it grows with the rate mismatch for one that cannot (the queue never drains).
# ---------------------------------------------------------------------------------------------

def pulse_backlog(trace: Trace, pids: set[int]) -> tuple[dict, list[tuple[float, float]]]:
    from collections import deque
    q: deque[int] = deque()
    depth = max_depth = sent = received = dropped = 0
    ages: list[float] = []
    spans: list[tuple[float, float]] = []
    over_at: int | None = None
    for e in trace.events:
        if e.cls != "COMM" or not e.name.startswith(("SND_PULSE", "REC_PULSE")):
            continue
        try:
            pid = _hexint(e.params.get("pid", "-1"))
        except ValueError:
            continue
        if pid not in pids:
            continue
        if e.name in ("SND_PULSE", "SND_PULSE_EXE"):
            sent += 1
            q.append(e.cycles)
            depth += 1
            if depth > max_depth:
                max_depth = depth
            if depth > 1 and over_at is None:
                over_at = e.cycles
        elif e.name.startswith("SND_PULSE"):   # SND_PULSE_DIS and friends: discarded by the kernel
            dropped += 1
        elif e.name == "REC_PULSE":
            received += 1
            if q:
                ages.append(trace.us(e.cycles - q.popleft()))
                depth -= 1
            if depth <= 1 and over_at is not None:
                spans.append((trace.us(over_at - trace.t0), trace.us(e.cycles - trace.t0)))
                over_at = None
    if over_at is not None and trace.events:
        spans.append((trace.us(over_at - trace.t0), trace.us(trace.events[-1].cycles - trace.t0)))
    out: dict = {"sent": sent, "received": received, "dropped": dropped, "max_depth": max_depth,
                 "final_depth": depth, "queued_pct": round(100.0 * depth / sent, 3) if sent else 0.0}
    s = Stats.of(ages)
    if s:
        out["age_us"] = s.as_dict()
    return out, spans

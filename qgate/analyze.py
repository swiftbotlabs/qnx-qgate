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
        pid, tid = pt
        if tid != self.tid:
            return False
        if self.pid is not None:
            return pid == self.pid
        return self.proc is not None and trace.proc_names.get(pid) == self.proc

    def resolve(self, trace: Trace) -> tuple[int, int] | None:
        if self.pid is not None:
            return (self.pid, self.tid)
        for pid, nm in trace.proc_names.items():
            if nm == self.proc:
                return (pid, self.tid)
        return None


@dataclass
class Result:
    metrics: dict[str, dict] = field(default_factory=dict)
    intervals: dict[str, list[tuple[float, float]]] = field(default_factory=dict)  # for the report
    notes: list[str] = field(default_factory=list)


def sched_latency(trace: Trace, sel: ThreadSel) -> tuple[Stats | None, list[tuple[float, float]]]:
    """READY -> RUNNING delay of one thread, in microseconds."""
    ready_at: int | None = None
    xs: list[float] = []
    spans: list[tuple[float, float]] = []
    for e, pt, st in thread_states(trace):
        if not sel.matches(trace, pt):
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
# the victim is RUNNING. Correct priority inheritance makes such a window impossible.
# The thread that has just made the chain end READY (e.g. the holder inside SyncMutexUnlock) is not
# counted while it finishes that kernel call, for at most WAKER_GRACE_US: the kernel trace shows the
# wake-up a few microseconds before the context switch.
# ---------------------------------------------------------------------------------------------

_CHAIN_EDGES = ("MUTEX", "REPLY")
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
    """Inversion windows of `victim`, following REPLY and MUTEX edges through any number of threads."""
    vpt = victim.resolve(trace)
    if vpt is None:
        raise KeyError(f"victim thread {victim.label!r} not in trace")
    labels = labels or {}
    holders = _mutex_holders(trace)
    running: dict[int, tuple[int, int]] = {}
    state: dict[tuple[int, int], tuple[str, int]] = {}
    prio: dict[tuple[int, int], int] = {}
    served_by: dict[tuple[int, int], tuple[int, int]] = {}
    woke_by: dict[tuple[int, int], tuple[tuple[int, int], int]] = {}  # thread -> (who made it READY, when)
    grace = int(WAKER_GRACE_US * trace.cycles_per_sec / 1_000_000)
    vprio = victim.prio
    windows: list[tuple[float, float]] = []
    chains: list[str] = []
    who: list[str] = []
    open_w: float | None = None
    open_desc = open_who = ""
    edges_seen = {"REPLY": 0, "MUTEX": 0}
    blocked_us = 0.0
    blocked_at: float | None = None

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
            else:
                break
            if nxt is None or nxt in path:
                break
            path.append(nxt)
            kinds.append(st[0])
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
            if srv and cl:
                served_by[cl] = srv
            continue
        if e.cls != "THREAD" or not e.name.startswith("TH"):
            continue
        pt = e.pid_tid()
        if not pt:
            continue
        st = e.name[2:]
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
        vblocked = state.get(vpt, ("",))[0] in _CHAIN_EDGES
        if vblocked and blocked_at is None:
            blocked_at = t
        elif not vblocked and blocked_at is not None:
            blocked_us += t - blocked_at
            blocked_at = None
        inv = False
        if vblocked and vprio is not None:
            path, kinds = chain()
            end = path[-1]
            if len(path) > 1 and state.get(end, ("",))[0] == "READY":
                wk = woke_by.get(end)
                intruders = [r for r in running.values()
                             if r not in path and prio.get(r, vprio) < vprio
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
                 "reply_edges": len(served_by)}
    if windows:
        i = max(range(len(durs)), key=durs.__getitem__)
        out["longest_us"] = round(durs[i], 3)
        out["longest_chain"] = chains[i]
        out["via_server_windows"] = sum(1 for c in chains if "-REPLY->" in c)
        ran: dict[str, float] = {}
        for w, dur in zip(who, durs):
            ran[w] = ran.get(w, 0.0) + dur
        out["ran_instead_us"] = {k: round(v, 1) for k, v in sorted(ran.items(), key=lambda kv: -kv[1])[:5]}
    return out, windows

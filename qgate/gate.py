"""Turn a config of checks into pass/fail verdicts, against hard limits and a baseline."""
from __future__ import annotations

import json
import tomllib
from dataclasses import dataclass, field

from . import analyze as A
from .trace import Trace


@dataclass
class Check:
    name: str
    kind: str
    status: str = "pass"  # pass | fail | error | info (hardware-only check reported on an emulated run)
    value: float | None = None
    baseline: float | None = None
    limit: float | None = None
    unit: str = "us"
    message: str = ""
    detail: dict = field(default_factory=dict)


def load_config(path: str) -> dict:
    with open(path, "rb") as fh:
        return tomllib.load(fh)


def _threads(cfg: dict) -> dict[str, A.ThreadSel]:
    out = {}
    for t in cfg.get("thread", []):
        out[t["label"]] = A.ThreadSel(
            label=t["label"], proc=t.get("proc"), pid=t.get("pid"), tid=t.get("tid", 1),
            prio=t.get("prio"), holder=bool(t.get("holder", False)))
    return out


def _judge(c: Check, spec: dict, base: dict | None, abs_key: str) -> None:
    """Fail on an absolute limit, or on a regression beyond regress_pct (+ slack) of baseline."""
    v = c.value
    if v is None:
        c.status, c.message = "error", "metric not found in trace (check selectors / tracing filters)"
        return
    if abs_key in spec:
        c.limit = float(spec[abs_key])
        if v > c.limit:
            c.status = "fail"
            c.message = f"{v:g} {c.unit} > limit {c.limit:g} {c.unit}"
            return
    if base is not None and c.name in base and "regress_pct" in spec:
        b = float(base[c.name])
        c.baseline = b
        allowed = b * (1 + float(spec["regress_pct"]) / 100.0) + float(spec.get("slack", 0))
        if v > allowed:
            c.status = "fail"
            c.message = (f"{v:g} {c.unit} vs baseline {b:g} {c.unit}: +{(v - b) / b * 100 if b else float('inf'):.0f}% "
                         f"(allowed {spec['regress_pct']}% + {spec.get('slack', 0)} slack)")
            return
    c.message = f"{v:g} {c.unit}" + (f" (baseline {c.baseline:g})" if c.baseline is not None else "")


def run_checks(trace: Trace, cfg: dict, baseline: dict | None = None,
               platform: str = "hardware") -> tuple[list[Check], dict]:
    """platform="qemu": checks marked `on = "hardware"` are measured and reported but never fail.

    Under emulation (QEMU TCG) wall-clock timing is noisy, but causal facts in the kernel trace (who ran while a
    higher-priority thread waited on a mutex, message-passing chains) stay exact.

    platform="qemu-icount": QEMU ran with -icount, so the guest clock follows the instruction count and timing
    repeats run to run. Wall-clock checks are enforced again, in virtual time, against a baseline captured the same
    way. They catch regressions in the code's own timing; they say nothing about real hardware latency.
    """
    th = _threads(cfg)
    checks: list[Check] = []
    spans: dict[str, list[tuple[float, float]]] = {}
    for i, spec in enumerate(cfg.get("check", [])):
        kind = spec["kind"]
        name = spec.get("name") or f"{kind}:{spec.get('thread') or spec.get('victim') or spec.get('tick') or i}"
        c = Check(name=name, kind=kind)
        try:
            if kind == "sched_latency":
                st, sp = A.sched_latency(trace, th[spec["thread"]])
                metric = spec.get("metric", "p99")
                c.value = getattr(st, metric) if st else None
                c.detail = st.as_dict() if st else {}
                spans[name] = sp
                _judge(c, spec, baseline, "max_us")
            elif kind == "kernel_call":
                st = A.kernel_call_time(trace, th[spec["thread"]], spec["call"])
                metric = spec.get("metric", "p99")
                c.value = getattr(st, metric) if st else None
                c.detail = st.as_dict() if st else {}
                _judge(c, spec, baseline, "max_us")
            elif kind == "periodic":
                d, misses = A.periodic(trace, str(spec["tick"]), float(spec["period_us"]),
                                       spec.get("deadline_us"), str(spec["done"]) if "done" in spec else None)
                c.detail = d
                spans[name] = misses
                if spec.get("metric", "misses") == "misses":
                    c.unit = "misses"
                    c.value = float(d.get("deadline_misses", 0)) if d["cycles"] > 1 else None
                    _judge(c, spec, baseline, "max_misses")
                else:
                    c.value = d.get("jitter_us", {}).get(spec.get("metric", "p99").split(".")[-1])
                    _judge(c, spec, baseline, "max_us")
            elif kind == "inversion":
                victim = th[spec["victim"]]
                others = [t for k, t in th.items() if k != spec["victim"]]
                d, wins = A.inversion(trace, victim, others)
                c.detail = d
                spans[name] = wins
                c.value = d["total_us"]
                _judge(c, spec, baseline, "max_total_us")
            elif kind == "blocking_chain":
                labels = {pt: t.label for t in th.values() if (pt := t.resolve(trace))}
                d, wins = A.blocking_chain(trace, th[spec["victim"]], labels)
                c.detail = d
                spans[name] = wins
                # min_mq_waits: the victim must have waited on a queue that often, or the trace missed the work and
                # the check examined nothing (an error, never a pass)
                # min_waits_followed: the victim must have blocked that often on a wait the check could follow (a
                # server thread, a mutex owner, a queue peer), or it examined too little to pass
                enough_mq = d.get("mq_waits", 0) >= int(spec.get("min_mq_waits", 0))
                enough = d.get("victim_waits_followed", 0) >= int(spec.get("min_waits_followed", 0))
                c.value = d["total_us"] if enough_mq and enough else None
                _judge(c, spec, baseline, "max_total_us")
                if not enough_mq:
                    c.message = (f"the victim waited on a message queue {d.get('mq_waits', 0)} time(s), fewer than "
                                 f"min_mq_waits = {spec['min_mq_waits']}: the trace missed the work")
                elif not enough:
                    c.message = (f"the check followed {d.get('victim_waits_followed', 0)} of the victim's waits, fewer "
                                 f"than min_waits_followed = {spec['min_waits_followed']}: it examined too little")
                if "min_waits_followed" in spec and d.get("victim_waits_followed"):
                    c.message += (f"; {d['victim_waits_followed']} of {d['victim_waits']} waits followed ("
                                  + ", ".join(f"{k} {v}" for k, v in d["followed_to"].items()) + ")")
                if d.get("longest_chain"):
                    c.message += f"; {d['windows']} window(s), longest {d['longest_us']:g} us: {d['longest_chain']}"
                if d.get("mq_waits"):
                    c.message += (f"; {d['mq_waits']} message-queue wait(s), {d['mq_waits_followed']} followed to a "
                                  f"thread already using that queue")
            elif kind == "deadlock":
                d, wins = A.send_reply_deadlock(trace, spec.get("proc"), float(spec.get("min_us", 0)))
                c.detail = d
                spans[name] = wins
                # no message, no Send/Reply edge and no mutex wait seen: nothing was checked, which is never a pass
                examined = d["messages"] + d["reply_edges"] + d["send_edges_mapped"] + d["mutex_waits"]
                c.value = d["total_us"] if examined else None
                spec = {"max_total_us": 0, **spec}
                _judge(c, spec, baseline, "max_total_us")
                if examined and not d.get("cycle"):
                    c.message += (f" ({d['messages']} messages paired, {d['reply_edges']} clients and "
                                  f"{d['send_edges_mapped']} connections in the wait-for graph, "
                                  f"{d['mutex_waits']} mutex waits with a known owner)")
                if not d.get("mutex_edges_used", True):
                    c.message += (f"; mutex edges off: the mutex owner word did not name the unlocking thread "
                                  f"{d['owner_word_mismatches']} time(s)")
                if d.get("cycle"):
                    c.message += (f"; {d['deadlocks']} deadlock(s) from {d['first_at_us']:.1f} us"
                                  f"{' (still deadlocked at end of trace)' if d.get('still_deadlocked_at_end') else ''}"
                                  f": {d['cycle']}")
            elif kind == "irq_latency":
                d, sp = A.irq_latency(trace, th[spec["thread"]], spec.get("intr"), float(spec.get("window_us", 2000)),
                                      float(spec["period_us"]) if "period_us" in spec else None)
                c.detail = d
                spans[name] = sp
                metric = spec.get("metric", "overruns")
                if d["wakeups"] == 0:
                    c.value = None   # no interrupt-driven wake-up seen: never a pass
                elif metric == "overruns":
                    c.unit = "overruns"
                    c.value = float(d["overruns"])
                    _judge(c, spec, baseline, "max_overruns")
                elif metric == "missed":
                    c.unit = "missed"
                    c.value = float(d["missed"]) if "missed" in d else None
                    if c.value is not None:
                        _judge(c, spec, baseline, "max_missed")
                else:
                    c.value = d["latency_us"][metric]
                    _judge(c, spec, baseline, "max_us")
                if c.value is None:
                    _judge(c, spec, baseline, "max_us")
                else:
                    c.message += (f" ({d['wakeups']} interrupt wake-ups, {d['overruns']} overruns"
                                  + (f", {d['missed']} missed while the handler was busy or READY, {d['absent']} absent while it waited"
                                     if "missed" in d else "") + ")")
            elif kind == "pulse_backlog":
                sel = th.get(spec.get("receiver", ""))
                pids = set()
                if sel is not None:
                    pt = sel.resolve(trace)
                    if pt:
                        pids.add(pt[0])
                elif "proc" in spec:
                    pids = {p for p, nm in trace.proc_names.items() if nm == spec["proc"]}
                else:
                    raise KeyError("receiver")
                d, sp = A.pulse_backlog(trace, pids)
                c.detail = d
                spans[name] = sp
                metric = spec.get("metric", "max_depth")
                if d["sent"] == 0:
                    c.value = None
                elif metric == "max_depth":
                    c.unit = "pulses"
                    c.value = float(d["max_depth"])
                    _judge(c, spec, baseline, "max_depth")
                elif metric == "queued_pct":
                    c.unit = "%"
                    c.value = float(d["queued_pct"])
                    _judge(c, spec, baseline, "max_pct")
                else:
                    c.value = d.get("age_us", {}).get(metric)
                    _judge(c, spec, baseline, "max_us")
                if c.value is None:
                    _judge(c, spec, baseline, "max_us")
                else:
                    c.message += f" ({d['sent']} sent, {d['received']} received, {d['final_depth']} queued at end)"
            else:
                c.status, c.message = "error", f"unknown check kind {kind!r}"
        except KeyError as ex:
            c.status, c.message = "error", f"config refers to unknown thread or field {ex}"
        if spec.get("on", "any") == "hardware" and c.status in ("fail", "pass"):
            if platform == "qemu-icount":
                c.message = "[qemu-icount: virtual time] " + c.message
            elif platform != "hardware":
                c.message = f"[{platform}: reported only] " + c.message
                c.status = "info"
        checks.append(c)
    return checks, spans


def baseline_from(checks: list[Check]) -> dict:
    return {c.name: c.value for c in checks if c.value is not None}


def merge_baselines(runs: list[dict]) -> dict:
    """Median per metric over several known-good runs (one run is noisy, especially under emulation)."""
    out = {}
    for k in sorted({k for r in runs for k in r}):
        xs = sorted(r[k] for r in runs if k in r)
        m = len(xs) // 2
        out[k] = xs[m] if len(xs) % 2 else (xs[m - 1] + xs[m]) / 2
    return out


def save_json(path: str, obj) -> None:
    with open(path, "w") as fh:
        json.dump(obj, fh, indent=2, sort_keys=True)
        fh.write("\n")

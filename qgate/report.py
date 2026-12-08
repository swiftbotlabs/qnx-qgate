"""JUnit XML and a single-file HTML report (no JavaScript, no external assets)."""
from __future__ import annotations

import html
from xml.sax.saxutils import escape, quoteattr

from .gate import Check
from .trace import Trace, thread_states


def junit(checks: list[Check], suite: str = "qnx-timing") -> str:
    fails = sum(c.status == "fail" for c in checks)
    errs = sum(c.status == "error" for c in checks)
    out = [f'<?xml version="1.0" encoding="UTF-8"?>',
           f'<testsuite name={quoteattr(suite)} tests="{len(checks)}" failures="{fails}" errors="{errs}">']
    for c in checks:
        out.append(f'  <testcase classname={quoteattr(suite + "." + c.kind)} name={quoteattr(c.name)}>')
        if c.status == "fail":
            out.append(f'    <failure message={quoteattr(c.message)}>{escape(repr(c.detail))}</failure>')
        elif c.status == "error":
            out.append(f'    <error message={quoteattr(c.message)}/>')
        elif c.status == "info":
            out.append(f'    <skipped message={quoteattr(c.message)}/>')
        out.append(f'    <system-out>{escape(c.message)}</system-out>')
        out.append('  </testcase>')
    out.append('</testsuite>')
    return "\n".join(out) + "\n"


_STATE_COLOR = {"RUNNING": "#2f9e44", "READY": "#f59f00", "MUTEX": "#e03131", "SEND": "#1c7ed6",
                "REPLY": "#4dabf7", "RECEIVE": "#adb5bd", "NANOSLEEP": "#dee2e6"}


def _lanes(trace: Trace, max_lanes: int = 10, first: list | None = None) -> dict[tuple[int, int], list[tuple[float, float, str]]]:
    lanes: dict[tuple[int, int], list[tuple[float, float, str]]] = {}
    last: dict[tuple[int, int], tuple[float, str]] = {}
    for e, pt, st in thread_states(trace):
        t = trace.us(e.cycles - trace.t0)
        if pt in last:
            t0, s0 = last[pt]
            lanes.setdefault(pt, []).append((t0, t, s0))
        last[pt] = (t, st)
    first = [pt for pt in (first or []) if pt in lanes]
    busy = first + [pt for pt in sorted(lanes, key=lambda pt: -sum(b - a for a, b, s in lanes[pt] if s == "RUNNING"))
                    if pt not in first]
    return {pt: lanes[pt] for pt in busy[:max(max_lanes, len(first))]}


def html_report(trace: Trace, checks: list[Check], spans: dict, title: str = "QNX timing report",
                window_us: tuple[float, float] | None = None, labels: dict | None = None, redact=None) -> str:
    """redact: a function that removes time values from a message (`check --no-times`); then the report shows
    verdicts, chains and thread states but no measured times, values, baselines or time axis."""
    labels = labels or {}
    lanes = _lanes(trace, first=list(labels))
    end = trace.us(trace.events[-1].cycles - trace.t0) if trace.events else 1.0
    lo, hi = window_us or (0.0, end)
    if window_us is None:
        # zoom on the longest window of the first failing check, so the problem is visible without JS
        for c in checks:
            if c.status == "fail" and spans.get(c.name):
                a, b = max(spans[c.name], key=lambda w: w[1] - w[0])
                pad = max(1000.0, (b - a) * 2)
                lo, hi = max(0.0, a - pad), min(end, b + pad)
                break
    W, lane_h, left = 960, 22, 170
    scale = (W - left - 10) / max(hi - lo, 1e-9)
    rows = []
    lanes = {pt: segs for pt, segs in lanes.items() if any(b >= lo and a <= hi for a, b, _ in segs)}
    for i, (pt, segs) in enumerate(lanes.items()):
        y = 30 + i * lane_h
        nm = trace.proc_names.get(pt[0], f"pid {pt[0]}")
        lab = f"{labels[pt]} ({nm} t{pt[1]})" if pt in labels else f"{nm} t{pt[1]}"
        rows.append(f'<text x="4" y="{y + 15}" class="l">{html.escape(lab[:30])}</text>')
        for a, b, s in segs:
            if b < lo or a > hi:
                continue
            x0 = left + (max(a, lo) - lo) * scale
            w = max(0.8, (min(b, hi) - max(a, lo)) * scale)
            col = _STATE_COLOR.get(s, "#ced4da")
            tip = s if redact else f"{s} {a:.1f}-{b:.1f} us"
            rows.append(f'<rect x="{x0:.1f}" y="{y + 3}" width="{w:.1f}" height="{lane_h - 6}" fill="{col}"><title>{tip}</title></rect>')
    h = 40 + len(lanes) * lane_h
    marks = []
    for c in checks:
        if c.status != "fail":
            continue
        for a, b in spans.get(c.name, []):
            if b < lo or a > hi:
                continue
            x0 = left + (max(a, lo) - lo) * scale
            w = max(1.5, (min(b, hi) - max(a, lo)) * scale)
            marks.append(f'<rect x="{x0:.1f}" y="20" width="{w:.1f}" height="{h - 20}" fill="#e03131" opacity="0.12"/>')
    svg = (f'<svg viewBox="0 0 {W} {h + 20}" role="img" aria-label="thread state timeline">'
           + ("" if redact else f'<text x="{left}" y="14" class="l">{lo:.0f} us</text><text x="{W - 80}" y="14" class="l">{hi:.0f} us</text>')
           + "".join(marks) + "".join(rows) + "</svg>")
    trs = []
    for c in checks:
        badge = {"pass": "ok", "fail": "bad", "error": "warn", "info": "inf"}[c.status]
        base = "" if c.baseline is None else f"{c.baseline:g}"
        lim = "" if c.limit is None else f"{c.limit:g}"
        val = "" if c.value is None else f"{c.value:g}"
        msg = c.message
        if redact:
            base = "" if not base else "‹t›"
            val = "" if not val else (val if c.value == 0 else "‹v›")
            msg = redact(msg)
        trs.append(f'<tr><td><span class="b {badge}">{c.status.upper()}</span></td><td>{html.escape(c.name)}</td>'
                   f'<td class="n">{val}</td><td class="n">{base}</td><td class="n">{lim}</td><td>{html.escape(msg)}</td></tr>')
    verdict = "FAIL" if any(c.status in ("fail", "error") for c in checks) else "PASS"
    legend = " ".join(f'<span><i style="background:{v}"></i>{k}</span>' for k, v in _STATE_COLOR.items())
    hdr = trace.header
    meta = html.escape(f"{hdr.get('TRACE_SYSNAME', 'QNX')} {hdr.get('TRACE_SYS_RELEASE', '')} · {hdr.get('TRACE_MACHINE', '')} · "
                       f"{hdr.get('TRACE_CPU_NUM', '?')} CPU · {len(trace.events)} events"
                       + ("" if redact else f" · {end / 1000:.1f} ms"))
    return f"""<!doctype html><html lang="en"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{html.escape(title)}</title><style>
:root{{--bg:#fff;--fg:#1a1b1e;--mut:#5c5f66;--line:#e9ecef}}
@media (prefers-color-scheme:dark){{:root{{--bg:#141517;--fg:#e9ecef;--mut:#a6a7ab;--line:#2c2e33}}}}
body{{background:var(--bg);color:var(--fg);font:15px/1.5 system-ui,sans-serif;margin:0;padding:16px;max-width:1000px;margin:auto}}
h1{{font-size:22px;margin:8px 0}} .v{{font-weight:700;font-size:28px}} .v.PASS{{color:#2f9e44}} .v.FAIL{{color:#e03131}}
.meta{{color:var(--mut)}} table{{border-collapse:collapse;width:100%;margin:16px 0;font-size:14px}}
td,th{{border-bottom:1px solid var(--line);padding:6px 8px;text-align:left;vertical-align:top}} .n{{text-align:right;font-variant-numeric:tabular-nums}}
.b{{border-radius:4px;padding:1px 6px;font-size:12px;font-weight:700;color:#fff}} .ok{{background:#2f9e44}} .inf{{background:#868e96}} .bad{{background:#e03131}} .warn{{background:#f59f00}}
.wrap{{overflow-x:auto}} svg{{min-width:640px;width:100%}} .l{{font-size:11px;fill:var(--mut)}}
.lg span{{margin-right:12px;font-size:12px;color:var(--mut)}} .lg i{{display:inline-block;width:10px;height:10px;margin-right:4px;border-radius:2px}}
</style></head><body>
<h1>{html.escape(title)}</h1><div class="v {verdict}">{verdict}</div><div class="meta">{meta}</div>
<table><thead><tr><th></th><th>Check</th><th class="n">Value</th><th class="n">Baseline</th><th class="n">Limit</th><th>Detail</th></tr></thead>
<tbody>{''.join(trs)}</tbody></table>
<h2 style="font-size:17px">Thread states {'around the worst failing window' if verdict == 'FAIL' else ''}</h2>
<div class="lg">{legend}</div><div class="wrap">{svg}</div>
<p class="meta">Shaded red: windows that broke a check. Source: QNX instrumented kernel trace (tracelogger).</p>
</body></html>
"""

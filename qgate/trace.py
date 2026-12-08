"""Parse QNX 8.0 `traceprinter` text output into timestamped events.

Format (QNX SDP 8.0 Utilities Reference, traceprinter):
    t:<clk_time> CPU:<cpu> <class> :<event> [P1 [P2 ...]]
clk_time is the low 32 bits of the cycle counter, in hex; the high 32 bits come from
`CONTROL :TIME msb:0x...` lines, and we also detect lsb roll-over ourselves.
Some events (PROCCREATE_NAME, wide-mode kernel calls) continue on indented lines
holding `key:value` pairs. Header lines `TRACE_<KEY>:: value` describe the trace.
"""
from __future__ import annotations

import gzip
import io
import lzma
import os
import re
import shutil
import subprocess
from dataclasses import dataclass, field
from typing import Iterable, Iterator

_EVENT_RE = re.compile(
    r"^t:0x(?P<clk>[0-9a-fA-F]+)\s+CPU:(?P<cpu>\d+)\s+(?P<cls>[A-Z_]+)\s*:(?P<rest>.*)$"
)
_HEADER_RE = re.compile(r"^\s*(TRACE_[A-Z_]+)::\s*(.*?)\s*$")
_KV_RE = re.compile(r"([A-Za-z_](?:[\w()]|->)*):\s*(\"[^\"]*\"|\S+?)(?:,|\s|$)")  # keys like info->pid


@dataclass
class Event:
    cycles: int  # full 64-bit cycle count
    cpu: int
    cls: str  # e.g. THREAD, KER_CALL, KER_EXIT, USREVENT, PROCESS, CONTROL, INT_ENTR
    name: str  # e.g. THRUNNING, MSG_SENDV, PROCCREATE_NAME
    params: dict[str, str] = field(default_factory=dict)
    raw: str = ""
    line: int = 0

    def pid_tid(self) -> tuple[int, int] | None:
        try:
            return int(self.params["pid"], 0), int(self.params["tid"], 0)
        except (KeyError, ValueError):
            return None


@dataclass
class Trace:
    header: dict[str, str]
    events: list[Event]
    cycles_per_sec: int
    proc_names: dict[int, str]
    warnings: list[str]

    def us(self, cycles: int) -> float:
        return cycles * 1_000_000.0 / self.cycles_per_sec

    @property
    def t0(self) -> int:
        return self.events[0].cycles if self.events else 0


def _parse_params(text: str) -> dict[str, str]:
    out: dict[str, str] = {}
    for m in _KV_RE.finditer(text):
        k, v = m.group(1), m.group(2).strip('"')
        out[k] = v
    return out


def parse_lines(lines: Iterable[str], cycles_per_sec: int | None = None) -> Trace:
    header: dict[str, str] = {}
    events: list[Event] = []
    warnings: list[str] = []
    msb = 0
    last_lsb: int | None = None
    cur: Event | None = None

    for n, raw in enumerate(lines, 1):
        line = raw.rstrip("\n")
        if not line.strip():
            continue
        m = _EVENT_RE.match(line)
        if m:
            clk = int(m.group("clk"), 16)
            cls = m.group("cls")
            rest = m.group("rest").strip()
            name, _, ptxt = rest.partition(" ")
            name = name.strip()
            params = _parse_params(ptxt)
            if cls == "USREVENT" and ":" in name:  # QNX 8.0 prints user events as EVENT:<code>
                name, _, code = name.partition(":")
                params.setdefault("id", code)
            if clk > 0xFFFFFFFF:  # QNX 8.0 traceprinter prints the full 64-bit cycle count
                cur = Event(clk, int(m.group("cpu")), cls, name, params, line, n)
                events.append(cur)
                msb, last_lsb = clk >> 32, clk & 0xFFFFFFFF
                continue
            lsb = clk
            if cls == "CONTROL" and name == "TIME" and "msb" in params:
                msb = int(params["msb"], 16)
                last_lsb = lsb
            elif last_lsb is not None and lsb < last_lsb and (last_lsb - lsb) > 0x80000000:
                msb += 1  # 32-bit roll-over between TIME control events
            last_lsb = lsb
            cur = Event((msb << 32) | lsb, int(m.group("cpu")), cls, name, params, line, n)
            events.append(cur)
            continue
        h = _HEADER_RE.match(line)
        if h:
            header[h.group(1)] = h.group(2)
            continue
        if cur is not None and not line.startswith("t:0x") and not line.lstrip().startswith(("TRACE", "--")):
            cur.params.update(_parse_params(line.strip()))
            continue
        if line.lstrip().startswith(("TRACEPRINTER", "TRACEPARSER", "--")):
            continue
        warnings.append(f"line {n}: not understood: {line[:80]}")

    cps = cycles_per_sec or int(header.get("TRACE_CYCLES_PER_SEC", "0") or 0)
    if cps <= 0:
        raise ValueError("TRACE_CYCLES_PER_SEC missing: pass cycles_per_sec explicitly")
    # Events from several CPUs are printed in buffer order; sort stably by time.
    events.sort(key=lambda e: e.cycles)
    names: dict[int, str] = {}
    for e in events:
        if e.cls == "PROCESS" and e.name.startswith("PROCCREATE") and "pid" in e.params:
            nm = e.params.get("name")
            if nm:
                names[int(e.params["pid"], 0)] = nm.rsplit("/", 1)[-1]
    return Trace(header, events, cps, names, warnings)


MAX_TEXT_BYTES = 2 << 30  # refuse more than 2 GiB of (decompressed) traceprinter text
KEV_MAGIC = b"TRACE_HEADER_BEGIN::"


def _capped(lines: Iterable[str], limit: int) -> Iterator[str]:
    n = 0
    for line in lines:
        n += len(line)
        if n > limit:
            raise ValueError(f"trace text larger than {limit} bytes: refusing (decompression bomb or wrong file?)")
        yield line


def sniff(path: str) -> str:
    """Kind of trace file, decided by content (not by name): kev | gzip | xz | text."""
    with open(path, "rb") as fh:
        head = fh.read(64)
    if head.startswith(KEV_MAGIC):
        return "kev"
    if head[:2] == b"\x1f\x8b":
        return "gzip"
    if head[:6] == b"\xfd7zXZ\x00":
        return "xz"
    if b"\x00" in head:
        raise ValueError(f"{path}: binary file that is neither a QNX .kev trace nor gzip/xz traceprinter text")
    return "text"


def parse_file(path: str, cycles_per_sec: int | None = None, max_bytes: int = MAX_TEXT_BYTES) -> Trace:
    """Parse a binary .kev trace, or traceprinter text (plain, .gz or .xz).

    A .kev file is decoded by qgate's own decoder (qgate/kev.py), so no SDP is needed. Set QGATE_TRACEPRINTER to
    the SDP's `traceprinter` (or QGATE_TRACEPRINTER=path to use the one on PATH) to decode through QNX's tool
    instead; scripts/kev_crosscheck.py shows both give the same events and the same verdicts.
    """
    kind = sniff(path)
    if kind == "kev":
        want = os.environ.get("QGATE_TRACEPRINTER")
        if not want:
            from .kev import parse_kev
            return parse_kev(path, cycles_per_sec)
        tp = shutil.which("traceprinter") if want == "path" else want
        if not tp:
            raise ValueError("QGATE_TRACEPRINTER=path but `traceprinter` is not on PATH (source qnxsdp-env.sh)")
        proc = subprocess.Popen([tp, "-f", os.path.abspath(path)], stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL)
        err: Exception | None = None
        try:
            text = io.TextIOWrapper(proc.stdout, encoding="utf-8", errors="replace")
            tr = parse_lines(_capped(text, max_bytes), cycles_per_sec)
        except ValueError as ex:
            err = ex
            proc.kill()
        finally:
            proc.stdout.close()
            rc = proc.wait()
        killed_by_us = err is not None and rc == -9
        if rc != 0 and not killed_by_us:
            raise ValueError(f"traceprinter failed on {path} (exit {rc})")
        if err is not None:
            raise err
        return tr
    opener = {"gzip": gzip.open, "xz": lzma.open}.get(kind, open)
    with opener(path, "rt", encoding="utf-8", errors="replace") as fh:
        return parse_lines(_capped(fh, max_bytes), cycles_per_sec)


def thread_states(trace: Trace) -> Iterator[tuple[Event, tuple[int, int], str]]:
    """Yield (event, (pid, tid), state) for every THREAD state-change event."""
    for e in trace.events:
        if e.cls == "THREAD" and e.name.startswith("TH"):
            pt = e.pid_tid()
            if pt:
                yield e, pt, e.name[2:]

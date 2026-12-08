"""Decode a binary QNX 8.0 .kev trace (tracelogger output) without the SDP.

Layout (QNX SDP 8.0 <sys/trace.h>): a text header from TRACE_HEADER_BEGIN:: to TRACE_HEADER_END::, then
TRACE_SYSPAGE_LEN bytes of system page, then 16-byte events: a header word and three data words.
  header: bits 31-30 structure (0 simple, 1 begin, 2 continue, 3 end of a combined event),
          bits 29-24 CPU, bits 14-10 class, bits 9-0 event code.
  data[0] is the low 32 bits of the cycle counter; data[1..2] carry the payload. A combined event
  (begin .. end) concatenates the payload words of all its parts.
Kernel calls (class 2): event & 0x7f = call number, & 0x80 = exit, & 0x200 = wide mode.

Names and parameter positions come from qgate/kevtable.py. The decoder fills the same Event/Trace objects as
the traceprinter-text parser, so every check runs unchanged on either input. scripts/kev_crosscheck.py compares
both paths event by event on any capture where the SDP's traceprinter text is also available.
"""
from __future__ import annotations

import re
import struct

from .kevtable import NAMES, PARAMS
from .trace import Event, Trace

HEADER_END = b"TRACE_HEADER_END::"
_CLASS = {1: "CONTROL", 2: "KER_CALL", 3: "INTERRUPT", 4: "PROCESS", 5: "SYSTEM", 6: "USREVENT", 7: "COMM"}
MAX_KEV_BYTES = 1 << 31


def _header(blob: bytes) -> tuple[dict[str, str], int]:
    end = blob.find(HEADER_END, 0, 4096)
    if not blob.startswith(b"TRACE_HEADER_BEGIN::") or end < 0:
        raise ValueError("not a QNX .kev trace (no TRACE_HEADER_BEGIN:: ... TRACE_HEADER_END::)")
    end += len(HEADER_END)
    text = blob[:end].decode("latin-1")
    hdr = {f"TRACE_{k}": v.strip() for k, v in re.findall(r"TRACE_([A-Z_]+)::(.*?)(?=TRACE_[A-Z_]+::|$)", text)}
    if hdr.get("TRACE_LITTLE_ENDIAN", "").upper() != "TRUE":
        raise ValueError("only little-endian .kev traces are supported (x86_64, aarch64)")
    if "16 byte" not in hdr.get("TRACE_ENCODING", ""):
        raise ValueError(f"unsupported TRACE_ENCODING {hdr.get('TRACE_ENCODING')!r}")
    return hdr, end + int(hdr.get("TRACE_SYSPAGE_LEN", "0") or 0)


def _s32(u: int) -> int:
    return u - (1 << 32) if u & 0x80000000 else u


def _fmt(kind: str, w: list[int], i: int) -> str | None:
    if kind == "str":
        raw = struct.pack(f"<{max(0, len(w) - i)}I", *w[i:]).split(b"\0", 1)[0]
        return raw.decode("utf-8", "replace")
    if i >= len(w):
        return None
    if kind == "hex16":
        return f"0x{(w[i] | (w[i + 1] << 32) if i + 1 < len(w) else w[i]):016x}"
    if kind == "hex8":
        return f"0x{w[i]:08x}"
    if kind == "intr":
        return f"0x{w[i]:x}({w[i]})"
    if kind == "dec64":
        return str(w[i] | (w[i + 1] << 32) if i + 1 < len(w) else w[i])
    return str(_s32(w[i]))


def _name(c: int, e: int) -> tuple[str, str]:
    if (c, e) in NAMES:
        return NAMES[(c, e)]
    if c == 2:
        call = e & 0x7F
        return ("KER_EXIT" if e & 0x80 else "KER_CALL"), f"KER_{call}/{call}"
    if c == 6:
        return "USREVENT", "EVENT"
    return _CLASS.get(c, f"CLASS{c}"), f"EV_{e}"


def parse_kev(path: str, cycles_per_sec: int | None = None) -> Trace:
    with open(path, "rb") as fh:
        blob = fh.read(MAX_KEV_BYTES + 1)
    if len(blob) > MAX_KEV_BYTES:
        raise ValueError(f"{path}: larger than {MAX_KEV_BYTES} bytes")
    hdr, off = _header(blob)
    n = (len(blob) - off) // 16
    events: list[Event] = []
    warnings: list[str] = []
    if (len(blob) - off) % 16:
        warnings.append(f"{(len(blob) - off) % 16} trailing bytes ignored")
    msb, last_lsb = 0, None
    part: list | None = None
    for k in range(n):
        h, d0, d1, d2 = struct.unpack_from("<4I", blob, off + 16 * k)
        st = h >> 30
        if st == 1:
            part = [h, d0, [d1, d2]]
            continue
        if st == 2:
            if part is not None:
                part[2] += [d1, d2]
            continue
        if st == 3:
            if part is None:
                warnings.append(f"event {k}: end of a combined event without its start")
                continue
            part[2] += [d1, d2]
            h, d0, words = part
            part = None
        else:
            words = [d1, d2]
        c, e, cpu = (h >> 10) & 0x1F, h & 0x3FF, (h >> 24) & 0x3F
        cls, name = _name(c, e)
        if c == 1 and e == 1:  # CONTROL TIME: msb in data[1]
            params = {"msb": f"0x{words[0]:08x}", "lsb(offset)": f"0x{words[1]:08x}"}
            msb, last_lsb = words[0], d0
        else:
            params = {}
            for pname, i, kind in PARAMS.get((c, e), ()):
                v = _fmt(kind, words, i)
                if v is not None:
                    params[pname] = v
            if c == 2 and e & 0x80 and "ret_val" not in params and words and words[0] == 0xFFFFFFFF:
                params = {"ret_val": "-1", "errno": str(words[1])}  # a failed call's exit: -1 and errno, not the table
            rv = params.get("ret_val")
            if rv == "0xffffffff":
                params["ret_val"] = "-1"  # traceprinter prints a failed call's -1 in decimal
            if name.startswith("CONNECT_DUPFD") and words and words[0] & 0xFFFF == 2:
                params["fd"] = str(words[0] >> 16)  # op 2 (REGISTER_DISC) carries the fd in the high half
            if c == 6:
                params.setdefault("id", str(e))
            if last_lsb is not None and d0 < last_lsb and (last_lsb - d0) > 0x80000000:
                msb += 1
            last_lsb = d0
        events.append(Event((msb << 32) | d0, cpu, cls, name, params, "", k + 1))
    if part is not None:
        warnings.append("trace ends inside a combined event")
    cps = cycles_per_sec or int(hdr.get("TRACE_CYCLES_PER_SEC", "0") or 0)
    if cps <= 0:
        raise ValueError("TRACE_CYCLES_PER_SEC missing: pass cycles_per_sec explicitly")
    events.sort(key=lambda ev: ev.cycles)
    names: dict[int, str] = {}
    for ev in events:
        if ev.cls == "PROCESS" and ev.name.startswith("PROCCREATE") and "pid" in ev.params:
            nm = ev.params.get("name")
            if nm:
                names[int(ev.params["pid"], 0)] = nm.rsplit("/", 1)[-1]
    return Trace(hdr, events, cps, names, warnings)

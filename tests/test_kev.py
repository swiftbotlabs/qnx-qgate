"""qgate's own .kev decoder on synthetic binary traces built here (no QNX files in the repo).

The layout follows <sys/trace.h> (QNX SDP 8.0): text header, system page, then 16-byte events
(header word, timestamp, two payload words; combined events continue over several records)."""
import os
import struct
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from qgate import kev, trace  # noqa: E402

SYSPAGE = 64


def hdr(cls, ev, cpu=0, st=0):
    return (st << 30) | (cpu << 24) | (cls << 10) | ev


def simple(cls, ev, t, a=0, b=0, cpu=0):
    return struct.pack("<4I", hdr(cls, ev, cpu), t, a, b)


def combined(cls, ev, t, words, cpu=0):
    words = list(words) + [0] * (len(words) % 2)
    pairs = [words[i:i + 2] for i in range(0, len(words), 2)]
    out = b""
    for n, (a, b) in enumerate(pairs):
        st = 1 if n == 0 else (3 if n == len(pairs) - 1 else 2)
        out += struct.pack("<4I", hdr(cls, ev, cpu, st), t, a, b)
    return out


def text_words(s):
    raw = s.encode() + b"\0"
    raw += b"\0" * (-len(raw) % 4)
    return list(struct.unpack(f"<{len(raw) // 4}I", raw))


def write_kev(events, little=True, cps=1_000_000_000):
    h = ("TRACE_HEADER_BEGIN::TRACE_VER_MAJOR::2TRACE_VER_MINOR::01"
         f"TRACE_{'LITTLE' if little else 'BIG'}_ENDIAN::TRUETRACE_ENCODING::16 byte events"
         f"TRACE_CYCLES_PER_SEC::{cps}TRACE_CPU_NUM::1TRACE_SYSPAGE_LEN::{SYSPAGE}TRACE_HEADER_END::")
    fd, path = tempfile.mkstemp(suffix=".kev")
    with os.fdopen(fd, "wb") as f:
        f.write(h.encode() + b"\0" * SYSPAGE + b"".join(events))
    return path


def sample():
    return [
        simple(1, 1, 0xFFFFFF00, 0x2, 0xFFFFFF00),                                  # CONTROL TIME msb 2
        combined(4, 192, 0xFFFFFF10, [0, 4100] + text_words("/tmp/rtdemo")),        # PROCCREATE_NAME
        combined(4, 1, 0xFFFFFF20, [4100, 1, 50, 2]),                                # THRUNNING pid 4100 tid 1 prio 50
        combined(2, 523, 0xFFFFFF30, [3, 1, 0, 1, 0, 0x101, 0x188, 5]),             # MSG_SENDV wide, coid 3
        combined(2, 593, 0x00000010, [0x1C235060, 0x45, 0x80000000, 0xB00E000E]),   # SYNC_MUTEX_UNLOCK, after roll-over
        simple(7, 0, 0x00000020, 0x15, 4100),                                        # COMM SND_MESSAGE
        simple(6, 7, 0x00000030, 1, 2),                                              # user event 7
    ]



class KevDecoder(unittest.TestCase):
    def test_decodes_names_params_and_time(self):
        p = write_kev(sample())
        try:
            tr = trace.parse_file(p)
        finally:
            os.unlink(p)
        names = [(e.cls, e.name) for e in tr.events]
        assert names == [("CONTROL", "TIME"), ("PROCESS", "PROCCREATE_NAME"), ("THREAD", "THRUNNING"),
                         ("KER_CALL", "MSG_SENDV/11"), ("KER_CALL", "SYNC_MUTEX_UNLOCK/81"), ("COMM", "SND_MESSAGE"),
                         ("USREVENT", "EVENT")]
        e = {e.name: e for e in tr.events}
        assert e["PROCCREATE_NAME"].params == {"ppid": "0", "pid": "4100", "name": "/tmp/rtdemo"}
        assert tr.proc_names == {4100: "rtdemo"}
        assert e["THRUNNING"].params == {"pid": "4100", "tid": "1", "priority": "50", "policy": "2"}
        assert e["MSG_SENDV/11"].params["coid"] == "0x00000003"
        u = e["SYNC_MUTEX_UNLOCK/81"].params
        assert u["owner"] == "-1341259762" and u["sync_p"] == "0x000000451c235060"
        assert e["SND_MESSAGE"].params == {"rcvid": "0x00000015", "pid": "4100"}
        assert e["EVENT"].params["id"] == "7"
        # cycle counter: msb from CONTROL TIME, +1 when the low word rolls over
        assert e["THRUNNING"].cycles == (2 << 32) | 0xFFFFFF20
        assert e["SYNC_MUTEX_UNLOCK/81"].cycles == (3 << 32) | 0x10


    def test_same_events_as_the_text_layout(self):
        """The decoder and the traceprinter-text parser produce the same Event objects for the same trace."""
        p = write_kev(sample()[:4])
        try:
            a = kev.parse_kev(p)
        finally:
            os.unlink(p)
        txt = "\n".join([
            "TRACE_CYCLES_PER_SEC:: 1000000000",
            "t:0xffffff00 CPU:00 CONTROL :TIME msb:0x00000002 lsb(offset):0xffffff00",
            "t:0xffffff10 CPU:00 PROCESS :PROCCREATE_NAME",
            "  ppid:0", "  pid:4100", "  name:/tmp/rtdemo",
            "t:0xffffff20 CPU:00 THREAD :THRUNNING pid:4100 tid:1 priority:50 policy:2",
            "t:0xffffff30 CPU:00 KER_CALL :MSG_SENDV/11 coid:0x00000003 sparts:1 rparts:1",
        ])
        b = trace.parse_lines(txt.splitlines())
        for x, y in zip(a.events, b.events):
            assert (x.cycles, x.cpu, x.cls, x.name) == (y.cycles, y.cpu, y.cls, y.name)
            for k, v in y.params.items():
                assert x.params.get(k) == v, (x.name, k)


    def test_rejects_bad_input(self):
        p = write_kev(sample(), little=False)
        try:
            with self.assertRaisesRegex(ValueError, "little-endian"):
                kev.parse_kev(p)
        finally:
            os.unlink(p)
        fd, p = tempfile.mkstemp(suffix=".kev")
        with os.fdopen(fd, "wb") as f:
            f.write(b"TRACE_HEADER_BEGIN::no end here" + b"\0" * 64)
        try:
            with self.assertRaises(ValueError):
                trace.parse_file(p)
        finally:
            os.unlink(p)


    def test_failed_call_exit_is_minus_one_and_errno(self):
        """A kernel call that fails exits with -1 and errno where its normal return values would be (traceprinter
        prints `ret_val:-1 errno:N`); a normal exit keeps the table's names."""
        p = write_kev([simple(1, 1, 0, 0, 0), simple(2, 223, 1, 0xFFFFFFFF, 260), combined(2, 223, 2, [8, 0, 0, 0])])
        try:
            tr = kev.parse_kev(p)
        finally:
            os.unlink(p)
        assert tr.events[1].params == {"ret_val": "-1", "errno": "260"}
        assert tr.events[2].params == {"msglen": "8", "priority": "0"}

    def test_thread_destroy_wide_layout(self):
        """ThreadDestroy(tid, priority, status): tid, priority, then the 64-bit status pointer. Seen on QNX 8.0
        aarch64le (QEMU virt), where a thread's exit logs `tid:0 priority:-1 status_p:0x0000000000000000`; on
        x86_64 every capture had tid = priority = 0, so the table first read the priority from the tid's word."""
        p = write_kev([simple(1, 1, 0, 0, 0), combined(2, 559, 1, [0, 0xFFFFFFFF, 0, 0]),
                       combined(2, 559, 2, [3, 10, 0x12345678, 0])])
        try:
            tr = kev.parse_kev(p)
        finally:
            os.unlink(p)
        assert tr.events[1].params == {"tid": "0", "priority": "-1", "status_p": "0x0000000000000000"}
        assert tr.events[2].params == {"tid": "3", "priority": "10", "status_p": "0x0000000012345678"}

    def test_unknown_codes_stay_visible(self):
        p = write_kev([simple(1, 1, 0, 0, 0), simple(2, 127, 1, 0, 0), simple(4, 63, 2, 0, 0)])
        try:
            tr = kev.parse_kev(p)
        finally:
            os.unlink(p)
        assert [(e.cls, e.name) for e in tr.events][1:] == [("KER_CALL", "KER_127/127"), ("PROCESS", "EV_63")]


if __name__ == "__main__":
    unittest.main()

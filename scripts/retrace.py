#!/usr/bin/env python3
"""Re-trace many builds in one QEMU boot: put programs in a QNX 8.0 image, run each scenario under the
instrumented kernel's tracelogger, copy every trace back and decode it with the SDP's traceprinter.

  scripts/retrace.py SCENARIOS.txt --bin DIR --out DIR [--image DIR] [--icount SPEC] [--settle S]

SCENARIOS.txt has one scenario per line:   name | [@trace=SECONDS] program args... [+ program2 args...]
(`program` is a file in --bin; blank lines and lines starting with # are skipped; an argument /data/opt/<file> is
packaged from --bin too, e.g. a config file or a program started through a wrapper). Each scenario runs as
    on -p 40 tracelogger -w -s <trace_s> -f /tmp/<name>.kev & sleep 1; /data/opt/<program> <args> > /tmp/<name>.out; echo "[exit $?]" >> /tmp/<name>.out
and produces <out>/<name>.kev, <name>.txt (traceprinter) and <name>.out (the program's own output; <name>.bg<i> for
each background program).

Needs the QNX SDP 8.0 environment (qnxsdp-env.sh: mkqnximage, traceprinter) and qemu-system-x86_64
(--arch aarch64le: programs built with qcc -Vgcc_ntoaarch64le, a mkqnximage --arch=aarch64le image booted on QEMU's
'virt' machine with qemu-system-aarch64; emulated, not a board).
Nothing from the SDP is written into this repository.
"""
from __future__ import annotations

import argparse
import os
import re
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
NAME_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9_.-]{0,63}")
ARG_RE = re.compile(r"[A-Za-z0-9_.,=/+-]{1,64}")
MAX_SCENARIOS = 64
ELF_MACHINE = {"x86_64": 62, "aarch64le": 183}   # ELF e_machine: EM_X86_64, EM_AARCH64


def parse_scenarios(path: str) -> list[tuple[str, str, list[str], int]]:
    out = []
    with open(path) as fh:
        for n, line in enumerate(fh, 1):
            line = line.strip()
            if not line or line.startswith("#"):
                continue
            name, sep, cmd = line.partition("|")
            name, words = name.strip(), cmd.split()
            if not sep or not NAME_RE.fullmatch(name) or not words:
                sys.exit(f"{path}:{n}: expected 'name | program args'")
            trace_s = 2
            if words[0].startswith("@trace="):             # optional per-scenario trace length, seconds
                trace_s = int(words.pop(0)[7:]) if words[0][7:].isdigit() else 0
                if not 1 <= trace_s <= 30 or not words:
                    sys.exit(f"{path}:{n}: bad @trace=")
            prog, args = words[0], words[1:]
            for w in [prog] + args:
                if not ARG_RE.fullmatch(w):
                    sys.exit(f"{path}:{n}: unsafe word {w!r} (letters, digits and _.,=/- only)")
            out.append((name, prog, args, trace_s))
    if not out or len(out) > MAX_SCENARIOS:
        sys.exit(f"{path}: need 1..{MAX_SCENARIOS} scenarios, got {len(out)}")
    if len({s[0] for s in out}) != len(out):
        sys.exit(f"{path}: duplicate scenario names")
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("scenarios")
    ap.add_argument("--bin", required=True, help="directory with the QNX programs (built for --arch) the scenarios run")
    ap.add_argument("--out", required=True)
    ap.add_argument("--arch", choices=("x86_64", "aarch64le"), default="x86_64")
    ap.add_argument("--image", help="image directory (default .qnx-image-retrace, or .qnx-image-retrace-aarch64le)")
    ap.add_argument("--icount", help="QEMU -icount spec, e.g. shift=0,sleep=off,align=off")
    ap.add_argument("--settle", type=float, default=0)
    ap.add_argument("--log", help="write the whole serial console session to this file")
    ap.add_argument("--tl-prio", type=int, default=40,
                    help="run tracelogger at this priority (with `on -p`): above the test's CPU loads (<= 30 here), so a "
                         "busy CPU cannot starve it and make the kernel drop trace buffers, and below the threads under "
                         "test (>= 50), so it does not delay them; 0 = tracelogger's default")
    a = ap.parse_args()
    sc = parse_scenarios(a.scenarios)
    progs = sorted({p for _, p, _, _ in sc} | {args[i + 1] for _, _, args, _ in sc
                                                 for i, w in enumerate(args) if w == "+" and i + 1 < len(args)})
    # an argument naming /data/opt/<file> (a program another program starts, e.g. through qrun, or a config file)
    # is packaged too, from --bin
    progs = sorted(set(progs) | {w[len("/data/opt/"):] for _, _, args, _ in sc for w in args
                                 if w.startswith("/data/opt/") and "/" not in w[len("/data/opt/"):]})
    for p in progs:
        f = os.path.join(a.bin, p)
        if not NAME_RE.fullmatch(p) or not os.path.isfile(f) or os.path.islink(f):
            sys.exit(f"missing program or file {f}")
        with open(f, "rb") as bf:
            hdr = bf.read(20)
        if hdr[:4] == b"\x7fELF" and int.from_bytes(hdr[18:20], "little") != ELF_MACHINE[a.arch]:
            sys.exit(f"{f} is not an {a.arch} program (ELF e_machine {int.from_bytes(hdr[18:20], 'little')})")
    if a.image is None:
        a.image = os.path.join(HERE, "..", ".qnx-image-retrace" + ("" if a.arch == "x86_64" else "-" + a.arch))
    qemu_bin = "qemu-system-x86_64" if a.arch == "x86_64" else "qemu-system-aarch64"
    for tool in ("mkqnximage", "traceprinter", qemu_bin):
        if not shutil.which(tool):
            sys.exit(f"{tool} not on PATH (source qnxsdp-env.sh)")
    os.makedirs(a.out, exist_ok=True)
    img = os.path.abspath(a.image)
    os.makedirs(img, exist_ok=True)
    if not os.path.isfile(os.path.join(img, "local", "options")):
        subprocess.run(["mkqnximage", "--type=qemu", f"--arch={a.arch}", "--noprompt", "--ssh-ident=none", "--cpu=1",
                        "--ram=512M", "--graphics=no", "--python=no", "--perl=no"], cwd=img, check=True,
                       stdout=subprocess.DEVNULL)
    custom = os.path.join(img, "local", "snippets", "data_files.custom")
    with open(custom, "w") as fh:
        for p in progs:
            f = os.path.abspath(os.path.join(a.bin, p))
            with open(f, "rb") as bf:
                perms = "0755" if bf.read(4) == b"\x7fELF" else "0644"   # data files (configs) are not executable
            fh.write(f"[uid=0 gid=0 perms={perms}] opt/{p}={f}\n")
    subprocess.run(["mkqnximage", "--build"], cwd=img, check=True, stdout=subprocess.DEVNULL)
    cmd = [sys.executable, "-u", os.path.join(HERE, "qnx_serial.py"), img, "--arch", a.arch, "--quiet", "--timeout", "600",
           "--settle", str(a.settle), "--cmd", f"waitfor /data/opt/{progs[0]} 60", "--cmd", "sleep 8"]
    if a.icount:
        cmd += ["--icount", a.icount]
    if a.log:
        cmd += ["--log", a.log]
    for name, prog, args, trace_s in sc:
        on = f"on -p {a.tl_prio} " if a.tl_prio else ""
        # "a ... + b ...": every program but the last runs in the background (e.g. a CPU load next to the test)
        parts, cur = [], [prog]
        for w in args:
            if w == "+":
                parts.append(cur)
                cur = []
            else:
                cur.append(w)
        parts.append(cur)
        bg = "".join(f"/data/opt/{p[0]} {' '.join(p[1:])} >/tmp/{name}.bg{i} 2>&1 & " for i, p in enumerate(parts[:-1]))
        fg = parts[-1]
        cmd += ["--cmd", f"{on}tracelogger -w -s {trace_s} -f /tmp/{name}.kev >/dev/null 2>&1 & sleep 1; {bg}"
                         f"/data/opt/{fg[0]} {' '.join(fg[1:])} >/tmp/{name}.out 2>&1; echo \"[exit $?]\" >>/tmp/{name}.out; wait"]
    for name, _, args, _ in sc:
        cmd += ["--fetch", f"/tmp/{name}.kev", os.path.join(a.out, f"{name}.kev"),
                "--fetch", f"/tmp/{name}.out", os.path.join(a.out, f"{name}.out")]
        for i in range(args.count("+")):          # the background programs' own output too
            cmd += ["--fetch", f"/tmp/{name}.bg{i}", os.path.join(a.out, f"{name}.bg{i}")]
    rc = subprocess.run(cmd).returncode
    if rc:
        print(f"retrace: QEMU session failed (rc {rc})", file=sys.stderr)
        return rc
    bad = 0
    for name, *_ in sc:
        kev = os.path.join(a.out, f"{name}.kev")
        if not os.path.isfile(kev) or os.path.getsize(kev) == 0:
            print(f"retrace: {name}: no trace", file=sys.stderr)
            bad += 1
            continue
        subprocess.run(["traceprinter", "-f", kev, "-o", os.path.join(a.out, f"{name}.txt")], check=True)
        with open(os.path.join(a.out, f"{name}.out"), errors="replace") as fh:
            last = " ".join((fh.read().strip().splitlines() or ["(no output)"])[-2:])
        print(f"{name}: {last}")
    return 1 if bad else 0


if __name__ == "__main__":
    sys.exit(main())

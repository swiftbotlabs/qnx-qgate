#!/usr/bin/env python3
"""Boot a mkqnximage QEMU image (x86_64, or aarch64le on the QEMU `virt` machine; no KVM needed) and run shell
commands over the serial console.

  qnx_serial.py IMAGE_DIR [--arch x86_64|aarch64le] [--cmd "cmd" ...] [--timeout S] [--log file]

Exits after running the commands and powering QEMU off. Prints the console transcript.
"""
import argparse, os, re, select, signal, subprocess, sys, time

PROMPT = re.compile(rb"(# |\$ )$")

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("image")
    ap.add_argument("--cmd", action="append", default=[])
    ap.add_argument("--timeout", type=float, default=300)
    ap.add_argument("--ram", default="512M")
    ap.add_argument("--smp", default="1")
    ap.add_argument("--log")
    ap.add_argument("--settle", type=float, default=0,
                    help="after login, wait this many HOST seconds before the first command, so boot-time services "
                         "(dhcpcd, sshd, startup scripts) are done before tracing; needed with --icount sleep=off, "
                         "where guest sleeps take almost no host time")
    ap.add_argument("--icount", metavar="SPEC",
                    help="pass -icount SPEC to QEMU (e.g. 'shift=3,sleep=off'): guest time follows the instruction "
                         "count, not the host clock, so timing no longer depends on host load")
    ap.add_argument("--fetch", nargs=2, action="append", default=[], metavar=("REMOTE", "LOCAL"),
                    help="copy a target file to the host (gzip+base64 over the serial console)")
    ap.add_argument("--quiet", action="store_true")
    ap.add_argument("--arch", choices=("x86_64", "aarch64le"), default="x86_64",
                    help="the image's architecture (mkqnximage --arch); aarch64le boots on QEMU's 'virt' machine")
    ap.add_argument("--machine", default="virt,gic-version=3",
                    help="aarch64le only: QEMU -machine (default virt,gic-version=3)")
    ap.add_argument("--cpu", default="cortex-a57", help="aarch64le only: QEMU -cpu (default cortex-a57)")
    a = ap.parse_args()
    out = os.path.join(a.image, "output")
    if a.arch == "x86_64":
        qemu = ["qemu-system-x86_64", "-accel", "tcg", "-cpu", "max", "-smp", a.smp, "-m", a.ram, "-nographic",
                "-drive", f"file={out}/disk-qemu.vmdk,if=ide,id=drv0", "-kernel", f"{out}/ifs.bin",
                "-netdev", "user,id=net0", "-device", "virtio-net-pci,netdev=net0",
                "-object", "rng-random,filename=/dev/urandom,id=rng0", "-device", "virtio-rng-pci,rng=rng0",
                "-serial", "mon:stdio", "-no-reboot"]
    else:
        # the devices mkqnximage's own QEMU run script uses for aarch64le (virtio-mmio, not PCI), on today's 'virt'
        # machine: the script's virt-4.2 preset is gone from current QEMU releases
        if not re.fullmatch(r"[a-z0-9.,=-]{1,64}", a.machine) or not re.fullmatch(r"[a-z0-9.-]{1,32}", a.cpu):
            sys.exit("qnx_serial: bad --machine or --cpu value")
        qemu = ["qemu-system-aarch64", "-accel", "tcg", "-machine", a.machine, "-cpu", a.cpu, "-smp", a.smp,
                "-m", a.ram, "-nographic",
                "-drive", f"file={out}/disk-qemu.vmdk,if=none,id=drv0", "-device", "virtio-blk-device,drive=drv0",
                "-kernel", f"{out}/ifs.bin",
                "-netdev", "user,id=net0", "-device", "virtio-net-device,netdev=net0",
                "-object", "rng-random,filename=/dev/urandom,id=rng0", "-device", "virtio-rng-device,rng=rng0",
                "-serial", "mon:stdio", "-no-reboot"]
    if a.icount:
        if not re.fullmatch(r"[a-z0-9=,]{1,64}", a.icount):
            sys.exit("qnx_serial: bad --icount value")
        qemu += ["-icount", a.icount]
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))   # so `finally` below also runs on kill/timeout
    p = subprocess.Popen(qemu, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, bufsize=0)
    try:
        sys.exit(_session(a, p))
    finally:   # any exit, error or interrupt: stop the guest so no QEMU is left behind
        if p.poll() is None:
            p.kill()
            p.wait()


def _session(a, p) -> int:
    buf = b""
    log = open(a.log, "wb") if a.log else None
    t0 = time.time()

    def read_until(pat, tmo):
        nonlocal buf
        end = time.time() + tmo
        while time.time() < end:
            r, _, _ = select.select([p.stdout], [], [], 0.5)
            if r:
                d = os.read(p.stdout.fileno(), 65536)
                if not d:
                    return False
                buf += d
                if not a.quiet:
                    sys.stdout.buffer.write(d); sys.stdout.flush()
                if log: log.write(d); log.flush()
                if pat.search(buf[-4096:]):
                    return True
        return False

    def send(s):
        p.stdin.write(s.encode() + b"\r"); p.stdin.flush()

    rc = 0
    if not read_until(re.compile(rb"login: $|# $"), a.timeout):
        print("\n[qnx_serial] no login prompt", file=sys.stderr); rc = 3
    else:
        print(f"\n[qnx_serial] booted in {time.time()-t0:.1f}s", file=sys.stderr)
        if buf.rstrip().endswith(b"login:"):
            send("root"); read_until(re.compile(rb"assword: ?$|# $"), 30)
            if buf.rstrip().endswith(b"assword:"):
                send("root"); read_until(PROMPT, 30)
        if a.settle > 0:
            read_until(re.compile(rb"(?!x)x"), a.settle)  # drain console output for a.settle host seconds
            buf = b""
            send("")
            read_until(PROMPT, 30)
        for c in a.cmd:
            buf = b""
            send(c)
            if not read_until(PROMPT, a.timeout):
                print(f"\n[qnx_serial] timeout on: {c}", file=sys.stderr); rc = 4; break
        for remote, local in (a.fetch if rc == 0 else []):
            buf = b""
            # the quotes keep the markers out of the shell's echo of this command line (a wrapped echo could
            # otherwise put "\nQGATE_B64_BEGIN" on the console before the data does)
            send(f"echo QGATE_B64_\"\"BEGIN; gzip -c {remote} | base64; echo QGATE_B64_\"\"END")
            if not read_until(re.compile(rb"QGATE_B64_END\r?\n.*(# |\$ )$", re.S), a.timeout):
                print(f"\n[qnx_serial] fetch timeout: {remote}", file=sys.stderr); rc = 5; break
            m = re.search(rb"\nQGATE_B64_BEGIN\r?\n(.*?)QGATE_B64_END", buf, re.S)
            import base64, binascii, gzip, zlib
            try:
                data = gzip.decompress(base64.b64decode(re.sub(rb"[^A-Za-z0-9+/=]", b"", m.group(1)) if m else b""))
            except (OSError, EOFError, binascii.Error, zlib.error) as ex:   # never write a damaged file
                print(f"\n[qnx_serial] fetch damaged: {remote}: {ex}", file=sys.stderr); rc = 6; break
            open(local, "wb").write(data)
            print(f"\n[qnx_serial] fetched {remote} -> {local} ({len(data)} bytes)", file=sys.stderr)
    p.stdin.write(b"\x01x"); p.stdin.flush()
    try: p.wait(10)
    except subprocess.TimeoutExpired: p.kill()
    return rc

if __name__ == "__main__":
    main()

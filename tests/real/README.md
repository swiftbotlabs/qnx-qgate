# Real QNX 8.0 captures (test fixtures)

Unmodified `traceprinter` output of `demo/rtdemo.c` running on QNX 8.0 (SDP 8.0, `procnto-smp-instr`, QEMU x86_64, one
CPU, no KVM), gzip'd with `gzip -9n`. They are the text output of our own demo app's runs: no QNX software, binaries or
images. Timing in them describes this app under emulation, not QNX performance.

How they were made: `scripts/capture.sh NAME ARGS` (build with `qcc -Vgcc_ntox86_64`, `mkqnximage --type=qemu
--arch=x86_64`, boot QEMU, `tracelogger -w -s 3` while `rtdemo --seconds 2 ARGS` runs, copy back over the serial
console, `traceprinter -f`), with `QGATE_SETTLE=20` (wait 20 host seconds after login so boot-time services are idle).
`icount/` adds `QGATE_ICOUNT=shift=0,sleep=off,align=off` (QEMU `-icount`). Captured 2026-12-04 on an ARM64 Linux
host (SDP host tools under `qemu-user`), one after another.

| file | QEMU | command on the target | capture wall time | rtdemo's own summary line |
|---|---|---|---|---|
| `tcg/good-1.txt.gz` | TCG | `rtdemo --seconds 2` | 40 s | `rtdemo: mutex=PRIO_INHERIT cycles=2003 deadline_misses(>500us)=55` |
| `tcg/good-2.txt.gz` | TCG | `rtdemo --seconds 2` | 40 s | `rtdemo: mutex=PRIO_INHERIT cycles=2004 deadline_misses(>500us)=70` |
| `tcg/good-3.txt.gz` | TCG | `rtdemo --seconds 2` | 39 s | `rtdemo: mutex=PRIO_INHERIT cycles=2002 deadline_misses(>500us)=39` |
| `tcg/good-4.txt.gz` | TCG | `rtdemo --seconds 2` | 40 s | `rtdemo: mutex=PRIO_INHERIT cycles=2002 deadline_misses(>500us)=21` |
| `tcg/good-5.txt.gz` | TCG | `rtdemo --seconds 2` | 40 s | `rtdemo: mutex=PRIO_INHERIT cycles=2002 deadline_misses(>500us)=43` |
| `tcg/nopi.txt.gz` | TCG | `rtdemo --seconds 2 --no-pi` | 39 s | `rtdemo: mutex=PRIO_NONE cycles=2002 deadline_misses(>500us)=16` |
| `tcg/slow.txt.gz` | TCG | `rtdemo --seconds 2 --msg-work-us 150` | 39 s | `rtdemo: mutex=PRIO_INHERIT cycles=2003 deadline_misses(>500us)=19` |
| `tcg/via-server.txt.gz` | TCG | `rtdemo --seconds 2 --via-server` | 41 s | `rtdemo: mutex=PRIO_INHERIT via-server cycles=2002 deadline_misses(>500us)=76` |
| `tcg/via-server-nopi.txt.gz` | TCG | `rtdemo --seconds 2 --via-server --no-pi` | 42 s | `rtdemo: mutex=PRIO_NONE via-server cycles=2002 deadline_misses(>500us)=46` |
| `icount/good-1.txt.gz` | -icount | `rtdemo --seconds 2` | 28 s | `rtdemo: mutex=PRIO_INHERIT cycles=2001 deadline_misses(>500us)=0` |
| `icount/good-2.txt.gz` | -icount | `rtdemo --seconds 2` | 29 s | `rtdemo: mutex=PRIO_INHERIT cycles=2001 deadline_misses(>500us)=0` |
| `icount/good-3.txt.gz` | -icount | `rtdemo --seconds 2` | 28 s | `rtdemo: mutex=PRIO_INHERIT cycles=2001 deadline_misses(>500us)=0` |
| `icount/good-4.txt.gz` | -icount | `rtdemo --seconds 2` | 29 s | `rtdemo: mutex=PRIO_INHERIT cycles=2001 deadline_misses(>500us)=0` |
| `icount/good-5.txt.gz` | -icount | `rtdemo --seconds 2` | 29 s | `rtdemo: mutex=PRIO_INHERIT cycles=2001 deadline_misses(>500us)=0` |
| `icount/nopi.txt.gz` | -icount | `rtdemo --seconds 2 --no-pi` | 28 s | `rtdemo: mutex=PRIO_NONE cycles=2001 deadline_misses(>500us)=0` |
| `icount/slow.txt.gz` | -icount | `rtdemo --seconds 2 --msg-work-us 150` | 29 s | `rtdemo: mutex=PRIO_INHERIT cycles=2001 deadline_misses(>500us)=0` |
| `icount/via-server.txt.gz` | -icount | `rtdemo --seconds 2 --via-server` | 30 s | `rtdemo: mutex=PRIO_INHERIT via-server cycles=2002 deadline_misses(>500us)=0` |
| `icount/via-server-nopi.txt.gz` | -icount | `rtdemo --seconds 2 --via-server --no-pi` | 30 s | `rtdemo: mutex=PRIO_NONE via-server cycles=2001 deadline_misses(>500us)=0` |
| `video/good.txt.gz` | TCG | `rtdemo --seconds 2` (2026-11-28 build, before `--via-server`) | - | - |
| `video/nopi.txt.gz` | TCG | `rtdemo --seconds 2 --no-pi` (2026-11-28 build) | - | - |

`video/` holds the two runs shown in the demo video (captured 2026-11-28 with the rtdemo of that day, which had no
store thread; `examples/rtdemo.toml` reads them unchanged).

`tests/test_real.py` checks every file: the good runs pass, `nopi` and `via-server-nopi` fail on the inversion checks
only, `slow` fails on the `MsgSend` median only, the baselines in `examples/` are the median of the five good runs of
each mode, and the `-icount` runs repeat the `MsgSend` timing. Spread: `scripts/spread.py -c examples/rtdemo.toml
tcg=$(ls tests/real/tcg/good-*.txt.gz | paste -sd,) icount=$(ls tests/real/icount/good-*.txt.gz | paste -sd,)`.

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

## Newer checks and third-party code (`faults/`, `thirdparty/`)

Captured 2026-12-04 with `scripts/retrace.py` (one QEMU boot per scenario file, `tracelogger -w` at priority 40,
printed with the SDP's `traceprinter`, gzip'd, unmodified). One broken and one fixed run per check, picked from the
120 runs of `bench/scenarios/` (all of them are summarised in `bench/retrace-results.json`). `faults/` and the
`pi_stress` runs: plain QEMU TCG; `cyclictest` runs: QEMU `-icount shift=0,sleep=off,align=off`. `tests/real/MANIFEST`
gives each file's config, `--platform` and expected exit code; `tests/test_real_causal.py` and `ci/run.sh` check them.

| file | command | the program's own last line |
|---|---|---|
| `faults/deadlock-broken-09.txt.gz` | `qfaults deadlock --nodes 6 --trip-ms 50 --seconds 1` | `qfaults: deadlock nodes=6 trip_ms=50 variant=broken nodes_alive_at_end=6` |
| `faults/deadlock-fixed-09.txt.gz` | `qfaults deadlock --nodes 6 --trip-ms 50 --seconds 1 --fixed` | `qfaults: deadlock nodes=6 trip_ms=50 variant=fixed nodes_alive_at_end=6` |
| `faults/irq-broken-04.txt.gz` | `qfaults irq --handler-prio 10 --hog-prio 30 --hog-burst-us 3000 --hog-period-us 5000 --seconds 1` | `qfaults: irq irq_period_us=1000 handler_prio=10 hog_prio=30 burst_us=3000 period_us=5000 interrupts_handled=411` |
| `faults/irq-fixed-04.txt.gz` | `qfaults irq --handler-prio 40 --hog-prio 30 --hog-burst-us 3000 --hog-period-us 5000 --seconds 1` | `qfaults: irq irq_period_us=1000 handler_prio=40 hog_prio=30 burst_us=3000 period_us=5000 interrupts_handled=1009` |
| `faults/pulse-broken-06.txt.gz` | `qfaults pulse --period-us 1000 --work-us 1200 --seconds 1` | `qfaults: pulse period_us=1000 work_us=1200 sent=1000 failed=0 handled=781` |
| `faults/pulse-fixed-06.txt.gz` | `qfaults pulse --period-us 1000 --work-us 200 --seconds 1` | `qfaults: pulse period_us=1000 work_us=200 sent=1000 failed=0 handled=999` |
| `thirdparty/pistress-bad-01.txt.gz` | `pi_stress --inversions=300 --groups=1` | `Total inversion performed: 301` |
| `thirdparty/pistress-good-01.txt.gz` | `pi_stress --inversions=300 --groups=1` | `Total inversion performed: 301` |
| `thirdparty/cyclictest-bad-01.txt.gz` | `qfaults load --prio 30 --burst-us 1000 --period-us 5000 --seconds 2 + cyclictest -p 20 -i 1000 -l 1000 -q -m` | `T: 0 (    2) P:20 I:1000 C:   1000 Min:     63 Act: 1068 Avg:  319 Max:    2953` |
| `thirdparty/cyclictest-good-01.txt.gz` | `qfaults load --prio 30 --burst-us 1000 --period-us 5000 --seconds 2 + cyclictest -p 80 -i 1000 -l 1000 -q -m` | `T: 0 (    2) P:80 I:1000 C:   1000 Min:     20 Act:   21 Avg:   20 Max:      24` |

`pi_stress` good and bad are the same command: the bad binary is built with `third_party/rt-tests/pi_stress-no-pi.patch`.
Both runs exit 0 and report their inversions as performed; only the kernel trace shows the bad one's inversions.

More unmodified rt-tests 2.11 programs with no planted bug, captured 2026-12-07 the same way with a 6 s trace window
(`@trace=6`, `--settle 30`), one run of five per workload and QEMU mode (all 40 runs are in `bench/RESULTS.md`):

| file | QEMU | command | the program's own last line |
|---|---|---|---|
| `thirdparty/ptsematest-tcg-01.txt.gz` | TCG | `ptsematest -p 80 -t 2 -i 1000 -d 500 -l 1000 -q` | `#3 -> #2, Min   -1, Cur    0, Avg -2147483648, Max    0` |
| `thirdparty/sigwaittest-icount-01.txt.gz` | -icount | `sigwaittest -p 80 -t 2 -i 1000 -d 500 -l 1000 -q` | `#3 -> #2, Min    4, Cur    5, Avg    5, Max    6` |
| `thirdparty/signaltest-tcg-01.txt.gz` | TCG | `signaltest -p 80 -t 2 -l 2000 -q` | `T: 1 (    3) P:80 C:   2000 Min:     11 Act: 1050 Avg:  745 Max:   22024` |
| `thirdparty/rt-migrate-test-icount-01.txt.gz` | -icount | `rt-migrate-test -p 60 -l 10 -q 3` | `Task 2 (prio 62) (pid 4): ... Avg: 6 us` |

ptsematest's empty statistics are its real behaviour on QNX 8.0: its sender unlocks a mutex that main locked, which
POSIX leaves undefined and the QNX kernel refuses (`SYNC_MUTEX_UNLOCK` returns -1, 2,004 times in this run), so each
receiver stays blocked on main's mutex until exit. That makes it a useful look-alike: a high-priority thread waiting on
a mutex whose owner sleeps, while another pair runs.

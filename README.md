# qgate: catch real-time regressions in QNX 8.0 apps on every commit

You choose an RTOS because timing must be deterministic. Most teams still find a timing bug late, on a bench, when a
control loop starts missing deadlines. **qgate** checks every commit instead. It records the QNX instrumented kernel's
event trace while your scenario runs (in QEMU or on a board), works out from the kernel events who ran, who waited and
on what, and fails the build when that behaviour regresses.

## Start here: the codelab (29 minutes)

**[Catch a priority inversion in a QNX 8.0 app with the kernel trace](https://apps.swiftbotlab.workers.dev/qnx-qgate/codelab)**
(source: [`docs/codelab.md`](docs/codelab.md)). Step by step, you boot QNX 8.0 in QEMU (no board, no KVM), plant a
priority-inversion regression in a small control-loop app, read it in the kernel trace, watch the gate fail the build
(`exit 1`), fix it, watch it pass (`exit 0`), and then hide the same bug behind a message-passing server and catch it
there too.

No SDP yet? See the gate on real QNX 8.0 captures in two minutes (Python 3.11+, no dependencies):

```
git clone https://github.com/swiftbotlabs/qnx-qgate && cd qnx-qgate
python3 -m qgate.cli check tests/real/tcg/nopi.txt.gz -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu --html report.html; echo "exit $?"
```
```
INFO  ctrl wake-up latency p99: [qemu: reported only] 74.971 us (baseline 79.8733)
INFO  ctrl deadline misses (500 us): [qemu: reported only] 16 misses > limit 0 misses
FAIL  ctrl priority inversion: 391.78 us > limit 0 us
FAIL  ctrl blocking chain inversion: 10727.1 us > limit 0 us; 182 window(s), longest 766.094 us: ctrl(50) -MUTEX-> logger(10) READY while io-usb-otg/t7(21) ran
PASS  client MsgSend round trip p50: 53.8718 us (baseline 82.9254)
exit 1
```

## Why a gate, not a trace viewer

A trace viewer (such as the System Profiler in the QNX Momentics IDE) is where an engineer goes to understand a trace
after something went wrong. qgate is the step that runs without anyone looking, on every commit:

| | trace viewer | qgate |
|---|---|---|
| Question it answers | what happened in this trace? | did this commit make scheduling worse than the baseline? |
| Who runs it | an engineer, after a bug report | CI, on every commit or pull request |
| Output | an interactive timeline | a verdict: exit `0` pass, `1` a check failed, `2` a check could not be evaluated (a missing thread or metric is never a pass), plus JUnit XML and a one-file HTML report zoomed on the first failure |
| What it checks | whatever you look for | the checks declared in a TOML file next to your code (below), against limits and a baseline that is the median of known-good runs |

## What it checks

| Check (`kind`) | What fails the build | Kind of fact | Enforced |
|---|---|---|---|
| `inversion` | a high-priority thread waits in `THMUTEX` while an unrelated lower-priority thread runs | causal | everywhere, including plain QEMU |
| `blocking_chain` | the same, through any chain of `MsgSend` servers and mutex holders: the thread at the end of the victim's chain is `READY` while a lower-priority thread outside the chain runs. Holders come from `SyncMutexUnlock`, servers from `MsgReceive`, priorities from the trace itself | causal | everywhere, including plain QEMU |
| `kernel_call` | a kernel call's duration (e.g. `MsgSend` round trip p50) regresses beyond `regress_pct` + `slack` of the baseline | relative timing | everywhere |
| `sched_latency`, `periodic` | wake-up latency, release jitter, response time or deadline misses over a limit or the baseline | wall-clock | on hardware, and in QEMU with `-icount`; reported only in plain QEMU |

The split matters. Under plain QEMU, wall-clock numbers swing from run to run, so a gate built on them is either flaky
or blind. The order of kernel events doesn't depend on emulation speed: if the control thread sat in `THMUTEX` while a
priority-30 thread ran, that inversion happened, however fast the emulated CPU was.

## Evidence: real QNX 8.0 captures, committed

`tests/real/` holds 20 unmodified `traceprinter` captures of [`demo/rtdemo.c`](demo/rtdemo.c) on QNX 8.0
(QEMU x86_64, one CPU, `tracelogger -w`), gzip'd. `python3 -m unittest discover -s tests` runs 29 tests,
10 of them on these captures, by default; a missing capture fails the run.

| capture (`tests/real/`) | rtdemo | gate | what failed |
|---|---|---|---|
| `tcg/good-1` … `good-5` | default | PASS, exit 0 (all five) | nothing |
| `tcg/nopi` | `--no-pi` | FAIL, exit 1 | mutex inversion 391.8 µs; blocking chain 10,727 µs |
| `tcg/slow` | `--msg-work-us 150` | FAIL, exit 1 | `MsgSend` p50 188.6 µs vs baseline 82.9 µs |
| `tcg/via-server` | `--via-server` | PASS, exit 0 | nothing |
| `tcg/via-server-nopi` | `--via-server --no-pi` | FAIL, exit 1 | blocking chain 7,311 µs (the mutex-only check sees 0 µs) |
| `icount/good-1` … `good-5` | default | PASS, exit 0 (all five) | nothing |
| `icount/nopi` | `--no-pi` | FAIL, exit 1 | blocking chain 5,290 µs (the mutex-only check sees 0 µs) |
| `icount/slow` | `--msg-work-us 150` | FAIL, exit 1 | `MsgSend` p50 157.0 µs vs baseline 26.9 µs |
| `icount/via-server` | `--via-server` | PASS, exit 0 | nothing |
| `icount/via-server-nopi` | `--via-server --no-pi` | FAIL, exit 1 | blocking chain 5,026 µs (the mutex-only check sees 0 µs) |
| `video/good` | default (the run in the demo video) | PASS, exit 0 | nothing |
| `video/nopi` | `--no-pi` (the run in the demo video) | FAIL, exit 1 | mutex inversion 7,748.1 µs in 85 windows, longest 2,374.6 µs; blocking chain 13,141 µs |

Under plain QEMU the deadline-miss count could not have told these apart: the five correct runs logged 17 to 67 missed
deadlines, the `--no-pi` run 16. That is why wall-clock checks are reported, not enforced, there.

The real-trace tests include a positive control: with the two inversion checks removed from the config, the `--no-pi`
capture passes the gate (exit 0); with them in, it fails (exit 1). The checks catch the bug, not the test.

## Repeatable timing in QEMU: `-icount` (measured)

With `-icount shift=0,sleep=off,align=off`, QEMU's guest clock follows the number of executed instructions instead of
the host clock. We captured the same default run five times each way (`tests/real/tcg/good-*`, `tests/real/icount/good-*`)
and measured the spread with `scripts/spread.py`:

| metric (5 identical default runs each) | plain TCG: min – max | `-icount`: min – max |
|---|---|---|
| `MsgSend` round trip p50 | 57.6 – 84.8 µs (×1.47) | **26.924 µs in all five runs** |
| `MsgSend` round trip p99 | 168.8 – 473.2 µs (×2.80) | 27.533 – 27.540 µs |
| ctrl deadline misses (> 500 µs) | 17 – 67 | **0 in all five runs** |
| ctrl wake-up latency p99 | 66.9 – 178.8 µs (×2.67) | 1.98 – 3.83 µs (×1.93) |
| ctrl response time p99 | 484.3 – 554.1 µs (×1.14) | 128.0 – 188.5 µs (×1.47) |

A capture took 28–30 s with `-icount` against 39–42 s without (`sleep=off` skips the guest's idle time;
`tests/real/README.md`). `-icount` works under TCG with no KVM; no error to report.

What we learned from it:

- **The message-passing timing repeats exactly.** The `MsgSend` median was the same to the nanosecond in all five runs,
  so a tight regression budget becomes usable in CI. Under plain TCG the same metric moved 47 % between identical runs.
- **Not everything freezes.** Wake-up and response-time tails still vary (×1.9 and ×1.5), most likely because device
  interrupts (serial console, network, entropy) still arrive on host time. Keep a margin on those limits.
- **A repeatable schedule is also a fixed schedule.** Under `-icount` the threads always meet in the same phase. In our
  `--no-pi` run the telemetry thread never collided with the lock: 0 deadline misses, and the mutex-only inversion check
  saw 0 µs. The blocking-chain check still failed the build: for 5,290 µs, threads below ctrl's priority (mostly the app's
  own client/server pair at 20, and `io-sock` at 21) ran while ctrl waited on the unboosted logger. Timing checks only see the schedules a run happens to hit; the causal check sees the
  missing priority inheritance itself.

So qgate has a third platform, `--platform qemu-icount`: wall-clock checks are enforced again, in virtual time, against
a baseline captured the same way (`examples/rtdemo-icount-baseline.json`). They catch regressions in the code's own
timing; they are not real-hardware latencies.

> All numbers in this repository describe this demo app's runs under QEMU emulation. They are not performance
> measurements of QNX.

## Use

```
pip install .            # or run python3 -m qgate.cli from the repo; Python 3.11+, no dependencies
qgate summary TRACE
qgate baseline good1.kev good2.kev good3.kev -c qgate.toml -o baseline.json     # median of known-good runs
qgate check TRACE -c qgate.toml -b baseline.json --platform qemu --junit junit.xml --html report.html
```
`TRACE` is a binary `.kev` from `tracelogger -w` (decoded by the SDP's own `traceprinter`, which must be on `PATH`) or
its `traceprinter` text output, plain or `.gz`/`.xz`; the kind is detected from the content. `--platform` is
`hardware` (default), `qemu` or `qemu-icount`.

Config ([`examples/rtdemo.toml`](examples/rtdemo.toml)): threads by process name (or pid) and tid; checks `inversion`,
`blocking_chain`, `kernel_call`, `sched_latency`, `periodic`; limits `max_*` and/or `regress_pct` + `slack` against the
baseline; `on = "hardware"` for wall-clock checks.

## Capture on QNX 8.0 in QEMU

```
source ~/qnx800/qnxsdp-env.sh
scripts/capture.sh good                                  # build rtdemo, mkqnximage image, boot QEMU, trace, copy back
scripts/capture.sh nopi --no-pi
scripts/capture.sh chain --via-server --no-pi
QGATE_ICOUNT=shift=0,sleep=off,align=off QGATE_SETTLE=20 scripts/capture.sh good-ic   # deterministic guest clock
```
`scripts/qnx_serial.py` drives the QEMU serial console. It needs no network or KVM, so it runs on a plain CI runner or
a laptop. Files come back over the console (gzip + base64).

Toolchain: QNX SDP 8.0 (`qcc -Vgcc_ntox86_64`), `mkqnximage --type=qemu --arch=x86_64`, `procnto-smp-instr`,
`tracelogger -w`, `traceprinter`. Target: QEMU x86_64. Tested from an ARM64 Linux host too: the x86_64 SDP host tools run
there under `qemu-user`.

## CI

`.github/workflows/ci.yml` runs all tests, the real-trace ones included, on x86_64 and ARM64 runners. The on-target job is
for your own self-hosted runner with your own QNX SDP install: the SDP and its licence credentials never belong on shared
CI machines.

## Layout

`qgate/` analyser (trace parser, metrics, chains, gate, JUnit + HTML report) · `demo/` rtdemo · `scripts/` capture,
spread and publish checks · `examples/` configs and baselines · `tests/` unit tests (synthetic traces in the
`traceprinter` layout) and real-trace tests (`tests/real/`) · `docs/` the codelab (`codelab.md`; `codelab.html` is built
by `python3 docs/build.py`) · [`CHANGELOG.md`](CHANGELOG.md).

No QNX software, binaries or images are included in this repository; the traces in `tests/real/` are text output of our
own demo app. Licence: Apache-2.0.

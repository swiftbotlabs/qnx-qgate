# qgate: a real-time regression gate for QNX 8.0, built on the kernel's own trace

You choose an RTOS because timing must be deterministic. Most teams still find a timing bug late, on a bench, when a
control loop starts missing deadlines. **qgate** checks every commit instead. It records the QNX instrumented kernel's
event trace while your scenario runs, works out what actually happened (who ran, who waited, on what), and fails the
build when the behaviour regresses.

**The key idea: separate what an emulator can prove from what it cannot.**

| Kind of check | Examples | Where it is enforced |
|---|---|---|
| **Causal** facts from the kernel trace | priority inversion (a high-priority thread blocked on a mutex while an unrelated lower-priority thread runs), message-passing round trips relative to a baseline | everywhere, **including QEMU** on any CI machine |
| **Wall-clock** timing | wake-up latency p99, deadline misses | on real target hardware; under QEMU they are measured and reported, never used to fail |

Under QEMU emulation, wall-clock numbers swing from run to run, so a gate built on them is either flaky or blind. The
order of kernel events doesn't depend on emulation speed: if the control thread sat in `THMUTEX` while a
priority-30 thread ran, that inversion happened, however fast the emulated CPU was. So the causal checks still catch
real bugs in emulated CI.

## What it looks like

```
$ qgate check traces/nopi.txt -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu --html report.html
INFO  ctrl wake-up latency p99: [qemu: reported only] ...
INFO  ctrl deadline misses (500 us): [qemu: reported only] ...
FAIL  ctrl priority inversion: ... us > limit 0 us
PASS  client MsgSend round trip p50: ...
```

The HTML report (one file, no JavaScript) zooms in on the first failing window: the control loop blocked on the mutex
(red), the telemetry thread running in its place, and the lock holder still waiting for the CPU.

## Demo: `demo/rtdemo.c`

A small QNX 8.0 program with five threads pinned to one CPU:

| thread | prio | role |
|---|---|---|
| ctrl | 50 | 1 kHz control loop (`clock_nanosleep` absolute), takes a shared mutex each cycle, emits user trace events 1 (released) and 2 (done) |
| logger | 10 | holds the same mutex ~300 µs every 10 ms |
| telem | 30 | unrelated busy work, triggered while the logger holds the lock |
| server / client | 25 / 20 | `MsgSend` / `MsgReceive` / `MsgReply` request every 5 ms |

`--no-pi` creates the mutex with `PTHREAD_PRIO_NONE` (the bug: QNX mutexes inherit priority by default, but portable
code or a semaphore used as a lock loses that). `--msg-work-us N` makes the server slower.

In our own runs (QNX 8.0, QEMU x86_64 TCG, 1 CPU; six captures), every default run passed, both `--no-pi` runs failed
on priority inversion, and the slow-server run failed on the `MsgSend` median. The trace also shows two QNX mechanisms
directly: the lock holder running at the waiter's priority (priority inheritance), and the server running at its
client's priority (message-driven priority inheritance).

> Numbers in this repository describe this demo app's runs under emulation. They are not performance
> measurements of QNX.

## Use

```
pip install .            # Python 3.11+, no dependencies
qgate summary TRACE.txt
qgate baseline good1.txt good2.txt good3.txt -c qgate.toml -o baseline.json   # median of known-good runs
qgate check TRACE.txt -c qgate.toml -b baseline.json --platform qemu --junit junit.xml --html report.html
```
`TRACE.txt` is `traceprinter` output of a `tracelogger -w` capture. Exit codes: `0` pass, `1` a check failed, `2` a check
could not be evaluated. A missing thread or metric is never a pass.

Config (`examples/rtdemo.toml`): threads by process name (or pid) and tid; checks `inversion`, `kernel_call`,
`sched_latency`, `periodic`; limits `max_*` and/or `regress_pct` + `slack` against the baseline; `on = "hardware"` for
wall-clock checks.

## Capture on QNX 8.0 in QEMU

```
source ~/qnx800/qnxsdp-env.sh
scripts/capture.sh good            # build rtdemo, mkqnximage image, boot in QEMU, trace, copy back, traceprinter
scripts/capture.sh nopi --no-pi
```
`scripts/qnx_serial.py` drives the QEMU serial console. It needs no network or KVM, so it runs on a plain CI runner or
laptop. Files come back over the console (gzip + base64).

Toolchain: QNX SDP 8.0 (`qcc -Vgcc_ntox86_64`), `mkqnximage --type=qemu --arch=x86_64`, `procnto-smp-instr`,
`tracelogger -w`, `traceprinter`. Target: QEMU x86_64. Tested from an ARM64 Linux host too: the x86_64 SDP host tools run
there under qemu-user.

## CI
`.github/workflows/ci.yml` runs the analyser tests on x86_64 and ARM64 runners on every push. The on-target job is for your own
self-hosted runner with your own QNX SDP install. The SDP and its licence credentials never belong on shared CI machines.

## Layout
`qgate/` analyser (trace parser, metrics, gate, JUnit + HTML report) · `demo/` rtdemo · `scripts/` capture tooling ·
`examples/` configs + baseline · `tests/` unit tests (synthetic traces in the documented `traceprinter` layout) and
real-trace tests (run when `QGATE_REAL_TRACES` points at your captures) · `docs/` codelab ([read it online](https://apps.swiftbotlab.workers.dev/qnx-qgate/codelab); `codelab.md` source,
`codelab.html` built by `python3 docs/build.py`).

No QNX software, images or traces are included in this repository. Licence: Apache-2.0.

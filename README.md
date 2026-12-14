# qgate: catch real-time regressions in QNX 8.0 apps on every commit

**Video (2:32):** https://youtu.be/jzEwIuWgzXc · **Codelab:** https://apps.swiftbotlab.workers.dev/qnx-qgate/codelab

> **Where QNX 8.0 shows**
> - **Files:** [`scripts/capture.sh`](scripts/capture.sh) builds with `qcc`, makes the image with `mkqnximage`, boots the instrumented `procnto-smp-instr` and records with `tracelogger -w`; [`demo/rtdemo.c`](demo/rtdemo.c) and [`demo/qfaults.c`](demo/qfaults.c) use `ChannelCreate`/`MsgSend`/`MsgReceive`/`MsgReply`, `MsgSendPulse`, `InterruptAttachThread`/`InterruptWait` and PI mutexes; [`tests/real/`](tests/real/) holds the unmodified `traceprinter` captures.
> - **Functions:** `qgate/kev.py` `parse_kev()` decodes the binary `.kev` kernel event trace with no SDP (checked against QNX's `traceprinter` on 464 captures), `qgate/trace.py` `parse_file()` reads either form; `qgate/analyze.py` `blocking_chain()`, `send_reply_deadlock()`, `irq_latency()` and `pulse_backlog()` work from the QNX kernel's thread states (`MUTEX`, `SEND`, `REPLY`, `RECEIVE`, `READY`) and kernel calls.
> - **Output:** `sh scripts/judge_check.sh` ends with `ALL 10 MATCH: every broken build fails the gate, every fixed one passes` (10 QNX 8.0 captures).
> - **Video:** 0:00 pi_stress on QNX 8.0 and the gate failing it; 1:28 an inversion through a POSIX message queue; 1:40 one inversion window from the kernel trace; 1:53 a bug behind a `MsgSend()` server; 2:10 140 builds re-traced on QNX 8.0.
>
> Version, target, toolchain: **QNX SDP 8.0**, target **QEMU x86_64** (`mkqnximage --type=qemu --arch=x86_64`), toolchain **`qcc -Vgcc_ntox86_64`**. Also **QNX 8.0 aarch64le on QEMU's emulated `virt` machine** (`qcc -Vgcc_ntoaarch64le`, `mkqnximage --arch=aarch64le`; [below](#aarch64le-qemu-virt); emulated, not a board).

**Built for this challenge:** the first commit is `7440464`, on 2026-11-29 ([full history](https://github.com/swiftbotlabs/qnx-qgate/commits/main)).
The rt-tests sources compile unmodified (our QNX glue is in [`third_party/rt-tests/`](third_party/rt-tests/README.md)), except
for the one-line patch that removes priority inheritance for the "bad" build: [`pi_stress-no-pi.patch`](third_party/rt-tests/pi_stress-no-pi.patch).

You choose an RTOS because timing must be deterministic. Most teams still find a timing bug late, on a bench, when a
control loop starts missing deadlines. **qgate** checks every commit instead. It records the QNX instrumented kernel's
event trace while your scenario runs (in QEMU or on a board), works out from the kernel events who ran, who waited and
on what, and fails the build when that behaviour regresses. When it fails, a model can propose the patch and qgate
re-traces it on QNX 8.0 before anyone reviews it: [10 of 10 bugs fixed within 3 patches, 3 of them held out](#a-model-proposes-the-fix-the-gate-decides).

## What it catches

qgate fails the build on causal facts read from the kernel trace. They hold under plain QEMU as well as on a board,
so the gate is not flaky in CI:

- **Priority inversion**, on a mutex or hidden behind a chain of `MsgSend()` servers. The chain is rebuilt from
  `MsgReceive`, `SyncMutexUnlock` and the priorities in the trace.
- **Deadlocks, message and mutex**: any ring of threads `SEND`-, `REPLY`- or `MUTEX`-blocked on each other, across
  processes, with no thread names configured. AB-BA lock order is found from the mutex owner the kernel logs with each
  `SyncMutexLock()` call, and so are rings that mix mutexes and messages.
- **Starved interrupt handlers**: periods of a device interrupt that were lost because the handler thread was still
  busy or waiting for the CPU (QNX keeps the line masked until `InterruptWait()`), plus interrupt-to-thread latency.
- **Pulse backlog**: a receiver that cannot keep up with the pulses sent to it.

**Fix verified by re-trace, on QNX 8.0.** For each bug class we built 10 broken and 10 fixed versions, ran each on
QNX 8.0 under QEMU with the instrumented kernel, and gated every trace. 140 runs; every broken build caught, no fixed
build flagged ([`bench/RESULTS.md`](bench/RESULTS.md), per-run detail in
[`bench/retrace-results.json`](bench/retrace-results.json)):

| bug planted | gate check(s) | broken builds caught | fixed builds flagged | platform |
|---|---|---|---|---|
| Send/Reply ring (K = 2..6 processes) | `no Send/Reply deadlock` | **10/10** | **0/10** | qemu |
| interrupt handler below a CPU load | `handler missed interrupts` | **10/10** | **0/10** | qemu |
| pulse consumer slower than producer | `consumer keeps up with its pulses` | **10/10** | **0/10** | qemu |
| rt-tests pi_stress, mutex without priority inheritance | `high priority inversion`, `high blocking chain inversion` | **10/10** | **0/10** | qemu |
| rt-tests cyclictest priority below a CPU load | `timer interrupt -> cyclictest thread, max` | **10/10** | **0/10** | qemu-icount |
| rtdemo --no-pi, direct and behind a server | `ctrl priority inversion`, `ctrl blocking chain inversion` | **10/10** | **0/10** | qemu |
| two mutexes taken in opposite orders (AB-BA) | `no deadlock (mutexes or Send/Reply)` | **10/10** | **0/10** | qemu |

**On third-party code, built from source.** [rt-tests](third_party/rt-tests/README.md), the Linux real-time test suite,
compiles for QNX 8.0 with a small glue layer. Two of its programs:

- `pi_stress` with its mutex's priority inheritance removed (a one-line patch) **runs to completion and exits 0 in all
  10 runs**, reporting every inversion as performed. qgate fails all 10 from the trace, with about one inversion
  window per inversion it performed (`high(3) -MUTEX-> low(1) READY while med(2) ran`). Unpatched, all 10 pass.
- `cyclictest` at priority 20 next to a priority-30 load: qgate's timer-interrupt-to-thread check fails all 10 runs
  (virtual time, QEMU `-icount`), in step with cyclictest's own Max. At priority 80 it passes all 10. (qgate measures
  from the interrupt, cyclictest from the requested wake-up time, so the two differ by design.)

**On an unmodified workload, with no planted bug.** rt-tests `pmqtest` (two pairs of threads at priority 80 and 79
passing POSIX message-queue messages) next to rt-tests `hackbench` (20 threads at priority 10 moving data through pipes,
served by QNX's own `pipe` resource manager), both built from the release unchanged, run 10 times: 5 under plain QEMU and
5 under `-icount` ([`bench/workload-pmqtest-hackbench.md`](bench/workload-pmqtest-hackbench.md), config
[`examples/pmqtest-hackbench.toml`](examples/pmqtest-hackbench.toml)). What qgate found:

- **No deadlock and no false alarm, after real work.** The whole-system Send/Reply check (no thread names) passed in all
  9 runs that captured the workload, after pairing 16,055 to 21,596 messages per run. Of hackbench's 15,354 to 20,250
  waits on the pipe server per run, 8,980 to 19,679 were deferred replies: at some point during the wait every pipe
  thread was back in `MsgReceive`. A rule that treats a server waiting in `MsgReceive` as stuck reports a deadlock on
  this capture; `ci/run.sh` breaks qgate that way on purpose and requires the capture's test to fail.
- **pmqtest's wake-up latency p99** stays under its limit in every `-icount` run (enforced in virtual time: PASS);
  under plain QEMU it is reported, not enforced.
- **One run it refused to judge.** In one `-icount` run the 2-second trace window closed before the programs started (the
  trace holds only the shell's `sleep`). With no pmqtest thread in the trace qgate answered exit 2, never a pass. That
  capture is a committed test too.
- **More unmodified workloads, 0 false positives in 50 runs.** Four more rt-tests programs, built from the 2.11 release
  unmodified: ptsematest, sigwaittest, signaltest and rt-migrate-test, 5 runs each under plain QEMU and 5 under `-icount`.
  All 40 passed. With pmqtest + hackbench: 50 runs, 49 clean passes, 0 false positives, 1 not judged (the run above).
  Table: [`bench/RESULTS.md`](bench/RESULTS.md). The runs found two qgate bugs, both fixed with tests (neither changed a
  verdict): mutex edges switched off on ptsematest, whose unlocks of another thread's mutex the kernel refuses, and a
  dead thread's teardown counted as a wake-up. One honest caveat: the simple `inversion` rule (victim in `THMUTEX`, any
  lower-priority thread running) flags all 10 ptsematest runs, because the mutex owner is asleep, not preempted; the
  chain check follows the wait to the sleeping owner and passes. ptsematest's config uses the chain check, and the
  naive config stays in CI as a control that must fail.
- **Message queues, followed.** On QNX 8.0 these are kernel message queues (`MSG_QUEUE_SEND`/`MSG_QUEUE_RECEIVE`, thread
  state `MQ_RECEIVE`; the `mqueue` server only shows up at `mq_open`). Each send and receive call logs the queue
  descriptor, so the chain check follows a thread waiting on a queue to the threads of its process that have already
  used that queue (see "Message queues" below). On the committed pmqtest capture it followed 1,836 of the four pmqtest threads'
  1,840 queue waits (the other 4 are each thread's first wait, before its peer had used the queue) and found no inversion.

**On a real open-source QNX project, unmodified: Eclipse Mosquitto.** The [Mosquitto](third_party/mosquitto/README.md)
2.0.23 MQTT broker and clients (its own build files carry QNX support), built from the mosquitto.org release with its
own Makefiles, build flags only. Each run: a broker and four clients on 127.0.0.1, every socket call a `MsgSend()` to
io-sock; a control subscriber and publisher at priority 30 and 25, a logger and a bulk publisher at 10. 30 runs (three
layouts, 5 under plain QEMU and 5 under `-icount` each), every program exited 0 in all of them
([`bench/RESULTS.md`](bench/RESULTS.md#eclipse-mosquitto-on-qnx-80)):
- **Control clients above io-sock's priority (30/25 vs io-sock's 21): qgate fails all 10.** The chain check followed
  998 to 1,032 of the subscriber's waits per run, 805 to 839 of them into io-sock, and found io-sock's threads holding
  its calls READY at 21 behind io-sock's work for priority-10 clients and, in 8 of 10 runs, behind the priority-25
  publisher: `ctl_sub(30) -REPLY-> io-sock/t34(21) READY while ...` (the decoded events are in the results). A finding about this deployment, not a bug claim: io-sock serves every client at its own priority.
- **Both fixes pass all 10 runs each**: the control clients at 20/15 (at or below io-sock), or the same 30/25 clients
  with io-sock started at 40 through its own tunable (`qnx.priority="40"`). No deadlock in any of the 30 runs after
  9,895 to 15,944 paired messages each.
- **It found three qgate bugs, now fixed with tests and CI positive controls.** The previous release gated the wrong
  process in all 10 "above" runs (two processes run `mosquitto_sub`; it took the first, the priority-10 logger) and
  passed 9 of them; it reported a false "deadlock" of a process waiting on itself (a `dup2()` connection, logged with
  `_NTO_COF_DUP2`, read as the process's own channel); and its chain edges did not follow a call into a server that
  defers replies, as io-sock does. Committed captures: `tests/real/thirdparty/mosquitto-*`.

**An upstream bug, before and after its fix release: libmosquitto 2.0.20 vs 2.0.21.** libmosquitto 2.0.20 runs your
`on_message`, `on_connect`, `on_publish` and `on_disconnect` handlers with its internal `callback_mutex` held; 2.0.21
copies the handler pointer under that mutex and releases it before calling the handler (compare `lib/handle_publish.c`,
`lib/handle_connack.c`, `lib/handle_pubackcomp.c` and `do_client_disconnect()` in `lib/connect.c` between the two
release tarballs). So a threaded client deadlocks on 2.0.20 when its `on_message` takes the application's own lock
while a control thread holding that lock switches the handler with `mosquitto_message_callback_set()` (every callback
setter takes `callback_mutex`). [`third_party/mosquitto/cbswap.c`](third_party/mosquitto/cbswap.c) is that client, one
source linked against each unmodified release; the broker and a publisher are 2.0.23
([`bench/scenarios/mosquitto-upstream.txt`](bench/scenarios/mosquitto-upstream.txt), plain QEMU, gate
[`examples/lockorder.toml`](examples/lockorder.toml), no configuration of thread names):
- **2.0.20: qgate fails 10 of 10 runs** and names the ring from the kernel's mutex-owner records:
  `cbswap-2.0.20/t1 -MUTEX-> cbswap-2.0.20/t3 -MUTEX-> cbswap-2.0.20/t1` (the control thread and the network thread).
  The client's own watchdog reports a stall in all 10; the gate says which two threads hold what.
- **2.0.21: 0 of 10 flagged.** The same two threads still wait on the app lock (8 to 18 owner-known mutex waits per
  run); every wait ends, and every run exits 0.
- A raw-event cross-check, without qgate's wait-for graph, finds the same two threads stuck in the `MUTEX` state for
  a second or more in all 10 2.0.20 runs and in none of the 2.0.21 runs
  ([`bench/upstream_count.py`](bench/upstream_count.py), `bench/mosquitto-upstream-results.json`).

The client-library deadlock fix that 2.0.21's changelog lists, #3175 ("potential deadlock in mosquitto_sub if `-W` is
used"), is a signal handler re-locking a mutex its own thread already holds. That re-lock never reaches the QNX kernel (on QNX 8.0 the
default mutex type is error-checking, `PTHREAD_MUTEX_DEFAULT` in `<pthread.h>`, and a single-thread re-lock involves
no other thread), so no kernel trace can show it and qgate does not claim it. The two-thread form above is the one a
kernel trace can see. Captures: `tests/real/thirdparty/mosquitto-upstream-{before-09,after-04}.txt.gz`,
tests: `tests/test_mosquitto_upstream.py`.

In the rtdemo set, 5 of the 10 broken builds route the mutex through a server: the mutex-only check passes all
5, and the chain check fails all 5.

**Message queues.** A queue has no priority inheritance, so the usual fix doesn't apply: if the thread that writes to
a queue runs below a CPU load, the reader waits however high its own priority is. `qfaults mqueue`
([`bench/scenarios/mqueue.txt`](bench/scenarios/mqueue.txt)) builds that: `ctrl` (priority 60) waits in `mq_receive()`
for a sensor thread while a priority-30 hog runs 3 ms in every 5. Broken: the sensor runs at 10. Fixed: at 60. In
5 + 5 runs under plain QEMU every broken run failed the gate (1,028 to 1,337 windows, `ctrl(60) -MQ-> qfaults/t2(10)
READY while qfaults/t3(30) ran`) and every fixed run passed, although the program delivered all its messages and
exited 0 in all ten. Before this round the same captures passed (the chain stopped at the queue). Two of them are in
`tests/real/faults/`, with CI positive controls. A queue shared between processes is opened through the `mqueue`
server under a different descriptor in each one; those waits are counted in the check's message, not followed.
A first session (1-s runs in a 2-s trace window) missed the program in 3 of 10 runs; the gate answered exit 2 on two
of them and passed the third, which held only the program's start-up. `min_mq_waits` in the config now makes that an
error too, and the scenarios run 2 s inside a 4-s window.

Reproduce (QNX SDP 8.0 sourced; rt-tests tarball from kernel.org):

```
third_party/rt-tests/build.sh rt-tests-2.11.tar.xz out          # pi_stress (good + no-PI), cyclictest, pmqtest, hackbench, qfaults, rtdemo
bench/retrace_all.sh rt out/bin out/pi-good out/pi-bad          # 140 traced runs, one QEMU boot per scenario file
python3 bench/verdicts.py rt --json bench/retrace-results.json --md bench/RESULTS.md   # exit 0 only if all hold
```

## Start here: the codelab (30 minutes)

**[Catch a priority inversion in a QNX 8.0 app with the kernel trace](https://apps.swiftbotlab.workers.dev/qnx-qgate/codelab)**
(source: [`docs/codelab.md`](docs/codelab.md)). Step by step, you boot QNX 8.0 in QEMU (no board, no KVM), plant a
priority-inversion regression in a small control-loop app, read it in the kernel trace, watch the gate fail the build
(`exit 1`), fix it, watch it pass (`exit 0`), and then hide the same bug behind a message-passing server and catch it
there too, and catch a Send/Reply deadlock between six processes.

**No SDP, no board? One command, about 15 seconds** (Python 3.11+, no dependencies). It runs qgate on 10 real QNX 8.0
kernel traces committed in [`tests/real/`](tests/real/): 5 broken builds and 5 fixed ones, and checks each exit code:

```
git clone https://github.com/swiftbotlabs/qnx-qgate && cd qnx-qgate
sh scripts/judge_check.sh
```

Expected output (abridged: the full run prints every check line; shown with `QGATE_OPTS=--no-times`, which replaces
time values with ‹t›, see the licence note below):

```
== rtdemo, mutex without priority inheritance   (expect exit 1)
FAIL  ctrl priority inversion: ‹t› > limit 0 us
FAIL  ctrl blocking chain inversion: ‹t› > limit 0 us; 182 window(s), longest ‹t›: ctrl(50) -MUTEX-> logger(10) READY while io-usb-otg/t7(21) ran
   exit 1: as expected
== rtdemo, fixed (priority inheritance on)   (expect exit 0)
   exit 0: as expected
== rtdemo, same bug hidden behind a MsgSend server   (expect exit 1)
PASS  ctrl priority inversion: 0 us
FAIL  ctrl blocking chain inversion: ‹t› > limit 0 us; 156 window(s), longest ‹t›: ctrl(50) -REPLY-> store(50) -MUTEX-> logger(10) READY while telem(30) ran
   exit 1: as expected
== rtdemo, behind the server, fixed   (expect exit 0)
   exit 0: as expected
== rt-tests pi_stress, PI removed (it still exits 0)   (expect exit 1)
FAIL  high priority inversion: ‹t› > limit 0 us
   exit 1: as expected
== rt-tests pi_stress, unmodified   (expect exit 0)
   exit 0: as expected
== six processes in a Send/Reply ring   (expect exit 1)
FAIL  no Send/Reply deadlock: ‹t› > limit 0 us; 1 deadlock(s) ...: qfaults[938003]/t1 -REPLY-> ... -SEND-> qfaults[938003]/t1
   exit 1: as expected
== same ring, last hop by MsgSendPulse()   (expect exit 0)
   exit 0: as expected
== message queue: writer below a CPU load   (expect exit 1)
FAIL  ctrl blocking chain inversion (message queue): ‹t› > limit 0 us; 1046 window(s), longest ‹t›: ctrl(60) -MQ-> qfaults/t2(10) READY while qfaults/t3(30) ran; ...
   exit 1: as expected
== message queue: writer at the reader's priority   (expect exit 0)
   exit 0: as expected

ALL 10 MATCH: every broken build fails the gate, every fixed one passes
```

In the third case the mutex-only check passes; only the chain check sees the inversion. The script exits 0 only
if all 10 match. `ci/run.sh` runs it on every push, with a positive control that blinds the chain check and requires the
script to fail. One capture, with an HTML report:

```
python3 -m qgate.cli check tests/real/tcg/nopi.txt.gz -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu --html report.html; echo "exit $?"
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
| `blocking_chain` | the same, through any chain of `MsgSend` servers, mutex holders and message-queue writers: the thread at the end of the victim's chain is `READY` while a thread outside the chain runs whose priority is below the victim's and not below the chain end's (one below the end is the kernel's dispatch latency, not a design fault). Holders come from `SyncMutexUnlock`, servers from `MsgReceive`, queue writers from the descriptor on `MSG_QUEUE_SEND`, priorities from the trace itself. `min_mq_waits` makes a trace with too few queue waits an error | causal | everywhere, including plain QEMU |
| `kernel_call` | a kernel call's duration (e.g. `MsgSend` round trip p50) regresses beyond `regress_pct` + `slack` of the baseline | relative timing | everywhere |
| `deadlock` | a set of threads `SEND`/`REPLY`/`MUTEX`-blocked only on each other (a ring across processes, an AB-BA lock order, or both mixed). Edges come from `MsgSend` coid -> `ConnectAttach` channel -> the threads receiving on it, from the thread that received each message, and from the mutex owner word of the waiter's own `SyncMutexLock` call (low 16 bits = owner tid, checked against every unlock in the trace; on a mismatch mutex edges are off and the message says so); a server waiting in `MsgReceive` (a deferred reply) never counts. A trace with no message and no mutex wait is an error, not a pass. No thread config | causal | everywhere |
| `irq_latency` (`missed`, `overruns`) | a periodic interrupt has periods with no delivery while its handler thread was `READY` or `RUNNING` the whole time around them; or it fires again while the handler is still `READY` | causal | everywhere |
| `pulse_backlog` (`queued_pct`) | more than a set share of the pulses sent to a receiver is still queued at the end of the trace | causal (counts) | everywhere |
| `irq_latency` (`p99`, `max`), `pulse_backlog` (`max_depth`, age) | interrupt -> handler running; queue depth and pulse age | wall-clock | on hardware and `-icount`; reported in plain QEMU |
| `sched_latency`, `periodic` | wake-up latency, release jitter, response time or deadline misses over a limit or the baseline | wall-clock | on hardware, and in QEMU with `-icount`; reported only in plain QEMU |

The split matters. Under plain QEMU, wall-clock numbers swing from run to run, so a gate built on them is either flaky
or blind. The order of kernel events doesn't depend on emulation speed: if the control thread sat in `THMUTEX` while a
priority-30 thread ran, that inversion happened, however fast the emulated CPU was.

## Evidence: real QNX 8.0 captures, committed

`tests/real/` holds 55 unmodified `traceprinter` captures on QNX 8.0 (45 on QEMU x86_64, 10 on QEMU's aarch64 `virt`
machine in `aarch64le/`, [below](#aarch64le-qemu-virt); one CPU, `tracelogger -w`), gzip'd. Of the x86_64 ones:
20 of [`demo/rtdemo.c`](demo/rtdemo.c) (below), and in `faults/` and `thirdparty/` one broken and one fixed run for each
newer check (AB-BA mutex lock order and a message queue included) and for rt-tests, two runs of the unmodified pmqtest + hackbench workload, one each of four more unmodified rt-tests programs, and five runs of Eclipse Mosquitto, two of them the upstream before/after pair ([`tests/real/MANIFEST`](tests/real/MANIFEST) gives each one's expected exit code).
`python3 -m unittest discover -s tests` runs 108 tests by default (`tests/test_real*.py`, `test_mosquitto*.py` and `test_clean_workloads.py` read the real captures); a missing capture fails the
run. The rtdemo captures:

| capture (`tests/real/`) | rtdemo | gate | what failed |
|---|---|---|---|
| `tcg/good-1` … `good-5` | default | PASS, exit 0 (all five) | nothing |
| `tcg/nopi` | `--no-pi` | FAIL, exit 1 | mutex inversion; blocking chain |
| `tcg/slow` | `--msg-work-us 150` | FAIL, exit 1 | `MsgSend` p50 over its baseline budget |
| `tcg/via-server` | `--via-server` | PASS, exit 0 | nothing |
| `tcg/via-server-nopi` | `--via-server --no-pi` | FAIL, exit 1 | blocking chain (the mutex-only check passes) |
| `icount/good-1` … `good-5` | default | PASS, exit 0 (all five) | nothing |
| `icount/nopi` | `--no-pi` | FAIL, exit 1 | blocking chain (the mutex-only check passes) |
| `icount/slow` | `--msg-work-us 150` | FAIL, exit 1 | `MsgSend` p50 over its baseline budget |
| `icount/via-server` | `--via-server` | PASS, exit 0 | nothing |
| `icount/via-server-nopi` | `--via-server --no-pi` | FAIL, exit 1 | blocking chain (the mutex-only check passes) |
| `video/good` | default (the run in the demo video) | PASS, exit 0 | nothing |
| `video/nopi` | `--no-pi` (the run in the demo video) | FAIL, exit 1 | mutex inversion in 85 windows; blocking chain |

Under plain QEMU the deadline-miss count could not have told these apart: the correct runs missed as many deadlines as
the `--no-pi` run. That is why wall-clock checks are reported, not enforced, there.

The real-trace tests include a positive control: with the two inversion checks removed from the config, the `--no-pi`
capture passes the gate (exit 0); with them in, it fails (exit 1). The checks catch the bug, not the test.

## Repeatable timing in QEMU: `-icount`

With `-icount shift=0,sleep=off,align=off`, QEMU's guest clock follows the number of executed instructions instead of
the host clock. We captured the same default run five times each way (`tests/real/tcg/good-*`, `tests/real/icount/good-*`)
and compared the spread with `scripts/spread.py` (run it on those captures to see the values).

What we learned from it:

- **The message-passing timing repeats exactly.** The `MsgSend` median was identical in all five `-icount` runs, so a
  tight regression budget becomes usable in CI. Under plain TCG the same metric moved between identical runs.
- **Not everything freezes.** Wake-up and response-time tails still vary under `-icount`, most likely because device
  interrupts (serial console, network, entropy) still arrive on host time. Keep a margin on those limits.
- **A repeatable schedule is also a fixed schedule.** Under `-icount` the threads always meet in the same phase. In our
  `--no-pi` run the telemetry thread never collided with the lock, and the mutex-only inversion check passed. The
  blocking-chain check still failed the build: threads below ctrl's priority (mostly the app's own client/server pair
  at 20, and `io-sock` at 21) ran while ctrl waited on the unboosted logger. Timing checks only see the schedules a run
  happens to hit; the causal check sees the missing priority inheritance itself.

So qgate has a third platform, `--platform qemu-icount`: wall-clock checks are enforced again, in virtual time, against
a baseline captured the same way (`examples/rtdemo-icount-baseline.json`). They catch regressions in the code's own
timing; they are not real-hardware latencies.

> **No timing results are published here.** The QNX licence (section 4.6(i)) bars publishing results of a performance
> evaluation of the QNX software without BlackBerry's written approval, so this README, the codelab and the entry show
> verdicts, counts and blocking chains only. `qgate check --no-times` prints exactly that; run it without the flag on
> your own captures to see the values. Gate verdicts never depend on QEMU's speed: the causal checks read event order.

## Binary `.kev` traces, no SDP needed

`qgate/kev.py` reads the file `tracelogger` writes: the text header, the system page, then 16-byte events (header word:
structure, CPU, class, event code; then the cycle counter's low word and two payload words, with longer events spread
over several records). The layout is the one in the SDP's public `<sys/trace.h>`; which payload word holds which
parameter (`coid`, `rcvid`, the mutex `owner` word, `info->pid`, thread priorities, ...) is in `qgate/kevtable.py`. We
built that table by matching our own captures event for event with the text QNX's `traceprinter` prints for them.

`scripts/kev_crosscheck.py` is the proof, and you can rerun it on your own captures: for every `X.kev` with its
`traceprinter` text next to it, both decoders must give the same events (cycle count, CPU, class, name), the same values
for every parameter a check reads, and the same verdict for every check of the matching `examples/*.toml`. On 464 of
our QNX 8.0 captures (32,031,789 events, 78,544,942 parameters, 1,788 check verdicts) it found no difference
(`bench/kev-crosscheck.json`). Two naming details are allowed by design: a system-log event that `traceprinter` calls
`SLOG` or `SLOG2` depending on its payload, and free-text log parameters, which no check reads.
`QGATE_TRACEPRINTER=path` (or a path to the tool) makes qgate decode through the SDP's `traceprinter` instead.
On 46 QNX 8.0 aarch64le captures (QEMU `virt`, [below](#aarch64le-qemu-virt)) the first run found one difference: the
table read `ThreadDestroy()`'s priority from the thread-id word, which every x86_64 capture had left ambiguous (both 0).
Fixed and tested (`tests/test_kev.py`); after the fix 0 of 46 aarch64le captures differ
(`bench/kev-crosscheck-aarch64le.json`), and 158 x86_64 ones rechecked still match.

## A model proposes the fix, the gate decides

```
export QGATE_LLM_KEY=...          # any OpenAI-compatible endpoint: QGATE_LLM_URL, QGATE_LLM_MODEL (default gemini-3.5-flash)
qgate explain trace.kev -c examples/lockorder.toml --platform qemu --source demo/qfaults.c --no-comments \
  --patch --apply patched/        # exact find/replace edits, checked to apply, patched source written to patched/
qgate explain ... --prompt-only   # print exactly what would be sent, send nothing
QGATE_LLM_KEY=... python3 scripts/fix_loop.py --work /tmp/fixloop   # the closed loop below (needs the SDP + QEMU)
```

The verdict never depends on a model: qgate fails the build from the kernel trace first. `explain` then gives the model
what a reviewer would read: the failing checks with their blocking chains, the **wait-for graph** at the middle of the
worst window, the kernel events of that window (who ran, who blocked on what, with priorities, in order), the command
line and the source (`--no-comments` strips comments). No time values are sent. The wait-for graph names each blocked
thread, the object it waits on and who holds it; mutexes are numbered in the order they are first contended, and the
owner comes from the owner word the kernel logs with `SyncMutexLock()` (low 16 bits = the owner's tid, checked against
every unlock in the trace). For the committed AB-BA capture:

```
qfaults/t2 (prio 21) waits for mutex M2, held by qfaults/t3 (prio 21) which is MUTEX
qfaults/t3 (prio 21) waits for mutex M1, held by qfaults/t2 (prio 21) which is MUTEX
```

**The closed loop.** [`scripts/fix_loop.py`](scripts/fix_loop.py) takes the person out of the middle, for each of 7
planted faults whose source we have and 3 held-out bugs (below):

1. it makes the *broken-only* program: the demo source with the fixed variant, the flag that selects it, the strings
   that name it and every comment removed (exact edits that must each hit once), so the model reads a program with a
   bug, not a program with a switch;
2. **control:** it builds that program with `qcc`, runs it on QNX 8.0 and gates the trace: it must FAIL, or the case
   is void;
3. it asks the model (`--patch`) for exact find/replace edits and/or a new command line (same program and subcommand,
   checked);
4. it applies the edits (fail closed), rebuilds, runs the program 3 times in one QEMU boot, gates every trace and checks
   the program's own output (exit 0 and its work counters above 0: the fix must not delete the work);
5. green = all 3 runs pass both. Otherwise the model gets the result back (compiler errors, or the checks still failing
   with the new wait-for graph) and tries again, at most 3 attempts.

**Positive control for green:** the known fix of each case, fed through the same loop (`--reference`), turns 10 of 10
green (`bench/fixloop/reference.json`), so a correct patch can pass and the gate is what rejects a wrong one.

| model (temperature 0) | 7 planted faults: green on the first patch / within 3 | 3 held-out bugs: first / within 3 | wrong patches the gate rejected |
|---|---|---|---|
| gemini-3-flash-preview | 6 of 7 / **7 of 7** | 3 of 3 / 3 of 3 | 1 |
| gemini-3.1-flash-lite | 5 of 7 / 6 of 7 (same in 3 runs) | 3 of 3 / 3 of 3 | 8 |

**Held out:** [`demo/svcmix.c`](demo/svcmix.c) was written after
those runs, with no fixed variant anywhere: a lookup thread that holds its cache lock across `MsgSend()` to a store
server that needs the same lock, two servers that sync with each other by `MsgSend()`, and three workers locking
three tables in a ring. The gate's stock deadlock check names each ring, and both models' first patches fixed all three.
**False rejections: 0.** We read every one of the 9 patches the gate rejected: none was a correct fix (the known fixes
pass 10 of 10 through the same loop).

What a one-shot answer cannot show: gemini-3-flash-preview first raised the queue writer to priority 40, a tie with
the disk driver `devb-eide`; the gate failed it on QNX 8.0 naming `devb-eide`, and the next patch (60) passed. The lite
model raised the pulse consumer's priority again and again, but no priority helps a consumer that needs more time per
pulse than the period, and the gate rejected every one. Its deadlock fix was not the textbook pulse: each node replies
before it forwards. The gate passes it and the nodes still forward every message (checked by hand).

All runs: [`bench/fixloop/`](bench/fixloop/README.md) (every prompt, answer, patched source and verdict; the 3 lite runs
gave the same answers except one priority value, as expected at temperature 0).

The earlier one-shot test of `explain` (`scripts/explain_eval.py`, 9 committed captures, no loop, sources that still
held both variants behind a flag) named the known fix in 4 of 9 (`bench/explain/`); it is kept for comparison.

## Use

```
pip install .            # or run python3 -m qgate.cli from the repo; Python 3.11+, no dependencies
qgate summary TRACE
qgate baseline good1.kev good2.kev good3.kev -c qgate.toml -o baseline.json     # median of known-good runs
qgate check TRACE -c qgate.toml -b baseline.json --platform qemu --junit junit.xml --html report.html
```
`TRACE` is a binary `.kev` from `tracelogger -w` (decoded by qgate itself, no SDP needed; see below) or
its `traceprinter` text output, plain or `.gz`/`.xz`; the kind is detected from the content. `--platform` is
`hardware` (default), `qemu` or `qemu-icount`.

Config ([`examples/rtdemo.toml`](examples/rtdemo.toml); also `deadlock.toml`, `irq.toml`, `pulse.toml`,
`pi_stress.toml`, `cyclictest.toml`): threads by process name (or pid) and tid; checks `inversion`, `blocking_chain`,
`deadlock`, `irq_latency`, `pulse_backlog`, `kernel_call`, `sched_latency`, `periodic`; limits `max_*` and/or `regress_pct` + `slack` against the
baseline; `on = "hardware"` for wall-clock checks.

## Use qgate in your CI

**GitHub Actions.** qgate is an Action ([`action.yml`](action.yml)). The job fails when a check fails, and the JUnit file
and the one-file HTML report are written for upload:

```
- uses: swiftbotlabs/qnx-qgate@v1            # release v1.0.0 (v1 moves only with compatible fixes); or pin a commit
  with:
    trace: traces/run.txt.gz      # traceprinter text from your pipeline
    config: qgate.toml
    baseline: baseline.json       # optional
    platform: qemu                # hardware | qemu | qemu-icount
```

This repository runs it on a committed QNX 8.0 capture of rt-tests `pi_stress` in
[`.github/workflows/gate.yml`](.github/workflows/gate.yml): on every push and pull request it gates the build named in
`ci/gated-build` (main: `fixed`, green). The open pull request [#1](https://github.com/swiftbotlabs/qnx-qgate/pull/1) switches it to `broken` (`pi_stress` built
without priority inheritance) and its check is red, although `pi_stress` itself exits 0 on that run.
Runs: [Actions](https://github.com/swiftbotlabs/qnx-qgate/actions). Releases: [v1.0.0](https://github.com/swiftbotlabs/qnx-qgate/releases/tag/v1.0.0).

**Any other CI.** Five lines of shell for any CI system (GitHub, GitLab, Jenkins, Buildkite, a cron job): Python 3.11+, no dependencies,
no install step. Put the trace your pipeline captured in `$TRACE`, and your config and baseline next to your code:

```
git clone --depth 1 --branch v1.0.0 https://github.com/swiftbotlabs/qnx-qgate .qgate   # the release; or pin a commit
export PYTHONPATH="$PWD/.qgate"
python3 -m qgate.cli check "$TRACE" -c qgate.toml -b baseline.json --platform qemu \
  --junit qgate-junit.xml --html qgate-report.html
# exit 0 = pass; 1 = a check failed and 2 = a check could not be evaluated: both fail the job
```

`$TRACE` is the `.kev` itself (no SDP on the runner) or `traceprinter` text (plain, `.gz` or `.xz`). Your CI keeps the JUnit file as a test result and the HTML report as an artifact.

**As a container.** [`Dockerfile`](Dockerfile) (`python:3.11-slim`, plus `git` and `file`) packages qgate and its own CI.
CI builds it on every push, runs the full CI inside it and pushes it as `ghcr.io/swiftbotlabs/qnx-qgate` (`:latest` and
the short commit hash), so `docker run --rm ghcr.io/swiftbotlabs/qnx-qgate` works without building. To build it yourself:

```
docker build -t qgate . && docker run --rm qgate     # qgate's own CI on its committed QNX 8.0 captures: exit 0
docker run --rm -u "$(id -u):$(id -g)" -v "$PWD:/w" -w /w qgate \
  qgate check "$TRACE" -c qgate.toml -b baseline.json --platform qemu --junit qgate-junit.xml   # your trace
```

`podman` takes the same commands. The build refuses to run if a QNX image or a binary `.kev` reached the build context
(`.dockerignore` keeps them out; the QNX licence forbids redistributing QNX software).

## Capture on QNX 8.0 in QEMU

```
source ~/qnx800/qnxsdp-env.sh
scripts/capture.sh good                                  # build rtdemo, mkqnximage image, boot QEMU, trace, copy back
scripts/capture.sh nopi --no-pi
scripts/capture.sh chain --via-server --no-pi
QGATE_ICOUNT=shift=0,sleep=off,align=off QGATE_SETTLE=20 scripts/capture.sh good-ic   # deterministic guest clock
```
Many builds in one boot: `scripts/retrace.py SCENARIOS.txt --bin DIR --out DIR` (see `bench/scenarios/`).
`scripts/qnx_serial.py` drives the QEMU serial console. It needs no network or KVM, so it runs on a plain CI runner or
a laptop. Files come back over the console (gzip + base64).

Toolchain: QNX SDP 8.0 (`qcc -Vgcc_ntox86_64`), `mkqnximage --type=qemu --arch=x86_64`, `procnto-smp-instr`,
`tracelogger -w`, `traceprinter`. Target: QEMU x86_64 (and aarch64le, below). Tested from an ARM64 Linux host too: the
x86_64 SDP host tools run there under `qemu-user`.

## aarch64le (QEMU virt)

The same capture, gate and decoder on QNX 8.0 for 64-bit Arm. This is QEMU's emulated `virt` machine (GICv3,
Cortex-A57, TCG, one CPU, 512 MB; captured on an x86_64 Linux host), the same instruction set as a Raspberry Pi 5 but
**not a board**: no real Arm hardware was used, and timing under emulation says nothing about a board's timing.

```
source ~/qnx800/qnxsdp-env.sh
QGATE_ARCH=aarch64le QGATE_SETTLE=20 scripts/capture.sh nopi --no-pi     # qcc -Vgcc_ntoaarch64le, mkqnximage --arch=aarch64le
python3 -m qgate.cli check traces/nopi.kev -c examples/rtdemo.toml --platform qemu --no-times; echo "exit $?"
scripts/retrace.py bench/scenarios/rtdemo.txt --arch aarch64le --bin DIR --out OUT --settle 20   # many builds, one boot
```

`scripts/qnx_serial.py --arch aarch64le` boots the image with `qemu-system-aarch64 -machine virt,gic-version=3 -cpu
cortex-a57` and the virtio-mmio disk, network and RNG devices of mkqnximage's own run script (whose `virt-4.2` preset
current QEMU releases no longer have). `scripts/retrace.py` refuses a program built for the other architecture.
x86_64 stays the default; its QEMU command line is unchanged.

Results, gate unchanged (same configs, no thresholds touched), every run of each set, captured 2026-12-12
([`bench/aarch64le-results.json`](bench/aarch64le-results.json)):

| bug planted (aarch64le) | gate check(s) | broken builds caught | fixed builds flagged |
|---|---|---|---|
| rtdemo `--no-pi`, direct and behind a server (`bench/scenarios/rtdemo.txt`) | `ctrl priority inversion`, `ctrl blocking chain inversion` | **10/10** | **0/10** |
| rtdemo `--seconds 2 --no-pi` vs default, `scripts/capture.sh` | same | **3/3** | **0/3** |
| Send/Reply ring, K = 2..6 processes (`bench/scenarios/deadlock.txt`) | `no Send/Reply deadlock` | **10/10** | **0/10** |

The same verdicts as on x86_64, including the server case: behind `--via-server` the mutex-only check passes all 5
and the chain check fails all 5. The binary `.kev` decoder and the SDP's `traceprinter` text gave the same exit code on
all 46. Ten of these captures are in [`tests/real/aarch64le/`](tests/real/aarch64le/) (in `tests/real/MANIFEST`, and
`tests/test_real_aarch64.py`, with a positive control: the `--no-pi` capture passes once the two inversion checks are
removed from the config, and fails with them in). Not run on aarch64le: the interrupt check (its test source is the
x86 PC's HPET), `-icount` timing, rt-tests and Mosquitto.

## CI

GitHub Actions runs the full gate on every push ([`.github/workflows/ci.yml`](.github/workflows/ci.yml)): `ci/run.sh`, then the
container image is built, the same CI runs inside it, and the image is pushed to `ghcr.io/swiftbotlabs/qnx-qgate`.
No QNX SDP or licence is used on GitHub's runners; the captures are committed test fixtures.
Runs: [Actions](https://github.com/swiftbotlabs/qnx-qgate/actions); image: [packages](https://github.com/swiftbotlabs/qnx-qgate/pkgs/container/qnx-qgate).

The same gate runs with one local command:

```
ci/run.sh          # exit 0 = PASS; writes ci/last-run.log
```

Or in a container, with nothing installed but docker or podman: `docker build -t qgate . && docker run --rm qgate`
([`Dockerfile`](Dockerfile); the log goes to stdout).

Its last full log is committed at [`ci/last-run.log`](ci/last-run.log). The log's `commit:` line is the hash of the
commit it tested (the log itself is committed right after it), with the date, host and every gate's exit code, and it
ends with `RESULT: PASS (N gates)`.

What it runs: the unit and real-capture tests, the README's two captures and every capture in `tests/real/MANIFEST`
through the CLI, eleven positive controls (ten break a check in a copy of the code and require its tests to fail; one
hides `file` and requires the publish check to refuse to run), a
check that the re-trace table above is the one `bench/verdicts.py` wrote, and a check that nothing from the QNX SDP, no
binary and no secret is in the tree or can reach the container image. It needs only Python 3.11+, gzip, git and `file`; no QNX SDP, no QEMU, no network.

To reproduce it as a judge:

```
git clone https://github.com/swiftbotlabs/qnx-qgate && cd qnx-qgate
git checkout <hash from the commit: line of ci/last-run.log>
ci/run.sh /tmp/my-run.log; echo "exit $?"      # expect exit 0 and the same gate list as ci/last-run.log
```

Re-running the captures themselves (not only gating the committed ones) needs your own QNX SDP 8.0 install: see
"Reproduce" under [What it catches](#what-it-catches) (`bench/retrace_all.sh`, one command per step).

## Layout

`qgate/` analyser (trace parser, metrics, chains, deadlocks, interrupts, pulses, gate, JUnit + HTML report) · `demo/`
rtdemo and qfaults · `third_party/rt-tests/` QNX glue and build script for rt-tests · `third_party/mosquitto/` the same for Eclipse Mosquitto · `bench/` re-trace scenarios,
runner and results (`bench/fixloop/`: every model patch, prompt and verdict) · `ci/` the local CI and its last log · `scripts/` capture, re-trace, spread, publish checks and the model patch loop (`fix_loop.py`) ·
`examples/` configs and baselines · `tests/` unit tests (synthetic traces in the `traceprinter` layout) and real-trace
tests (`tests/real/`) · `docs/` the codelab (`codelab.md`; `codelab.html` is built
by `python3 docs/build.py`) · [`CHANGELOG.md`](CHANGELOG.md).

No QNX software, binaries or images are included in this repository, and no rt-tests or Mosquitto source; the traces
in `tests/real/` are text output of runs of our demo apps and of rt-tests and Mosquitto built from source. Licence: Apache-2.0
(`third_party/rt-tests/pi_stress-no-pi.patch`: GPL-2.0-or-later, like the file it changes).

---
title: Catch a priority inversion in a QNX 8.0 app with the kernel trace
description: Run QNX 8.0 in QEMU, plant a priority-inversion regression, read it in the kernel trace, and make CI fail the build on it. About 30 minutes.
---

<!-- codelab metadata: id qnx-priority-inversion-kernel-trace · categories QNX, Real-time, Debugging, CI · 30 min -->

# Catch a priority inversion in a QNX 8.0 app with the kernel trace

## What you'll build
Duration: 1:00

A small real-time program for QNX 8.0 with a 1 kHz control loop, a logger that shares the loop's mutex, and a busy
telemetry thread. In about 30 minutes you will:

1. Run it on QNX 8.0 in QEMU (no board, no KVM needed).
2. Plant a regression: an **unbounded priority inversion**.
3. Read the inversion line by line in the instrumented kernel's trace.
4. Make a CI gate fail the build on it (`exit 1`), fix it, and watch the gate pass (`exit 0`).
5. Hide the same bug behind a QNX message-passing server, and catch it there too.
6. Catch a Send/Reply deadlock in a ring of six server processes (`qfaults deadlock --nodes 6`), with no thread
   names configured.
7. Optional: let a model propose the fix and have qgate prove or reject it on QNX 8.0.

The video of the same tool (2:32): https://youtu.be/jzEwIuWgzXc

What you need: a Linux host (x86_64; ARM64 works too, see the last step), QNX SDP 8.0 installed with a free
[QNX Everywhere](https://qnx.software/en/developers/get-started/qnx-everywhere) licence, `qemu-system-x86_64`, Python 3.11+,
and this repository: `git clone https://github.com/swiftbotlabs/qnx-qgate && cd qnx-qgate`.

**Not in the 30 minutes: getting the SDP.** The step times start once QNX SDP 8.0 is installed. Before that you need a
myQNX account and the free licence (QNX's own web forms), then the QNX Software Center
downloads and installs SDP 8.0 plus four packages (`mkqnximage`, the QEMU target, the virtio startup and the
microkernel tools). On an ARM64 Linux host the Software Center's x86_64 command line runs under `qemu-user`. Once the
SDP is in, building the image, booting QNX 8.0 in QEMU and building the demo are each one command. If you have no SDP
yet, step 1 still works: it needs only Python.

## See the gate work first
Duration: 2:00

Before building anything, run the gate on two real QNX 8.0 captures of the program you are about to write. They are
committed in `tests/real/` (this step needs no SDP):

```
python3 -m qgate.cli check tests/real/tcg/good-1.txt.gz -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu; echo "exit $?"
python3 -m qgate.cli check tests/real/tcg/nopi.txt.gz   -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu; echo "exit $?"
```

The second one is the bug you are about to plant:

```
INFO  ctrl wake-up latency p99: [qemu: reported only] ‹t› (baseline ‹t›)
INFO  ctrl deadline misses (‹t›): [qemu: reported only] 16 misses > limit 0 misses
FAIL  ctrl priority inversion: ‹t› > limit 0 us
FAIL  ctrl blocking chain inversion: ‹t› > limit 0 us; 182 window(s), longest ‹t›: ctrl(50) -MUTEX-> logger(10) READY while io-usb-otg/t7(21) ran
PASS  client MsgSend round trip p50: ‹t› (baseline ‹t›)
exit 1
```

Exit code `1` is what fails a CI job. The rest of this codelab produces that trace yourself, from source.

## Set up QNX 8.0 in QEMU
Duration: 5:00

Install the `mkqnximage` host tool from the QNX Software Center along with SDP 8.0, source the SDP environment and build
a minimal image:

```
source ~/qnx800/qnxsdp-env.sh
mkdir -p ~/qnx-vm && cd ~/qnx-vm
mkqnximage --type=qemu --arch=x86_64 --noprompt --ssh-ident=none --cpu=1 --ram=512M --graphics=no
```

One CPU keeps the experiment honest: on a single core, thread priorities alone decide who runs.
The image boots the instrumented kernel (`procnto-smp-instr`) and includes `tracelogger`.

Boot it with a serial console:

```
qemu-system-x86_64 -accel tcg -cpu max -smp 1 -m 512M -nographic \
  -drive file=output/disk-qemu.vmdk,if=ide -kernel output/ifs.bin -serial mon:stdio
```

Wait for `Startup complete`, then check with `uname -a` (`QNX noname 8.0.0 ... x86pc x86_64`). Quit QEMU with Ctrl-A then X.

## Write the program
Duration: 4:00

Open [`demo/rtdemo.c`](../demo/rtdemo.c). The parts that matter:

```c
/* The control loop: absolute-time 1 kHz loop, marked with user trace events */
clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, _NTO_TRACE_USERFIRST + 1, cycle, 0); /* released */
spin_us(100);                         /* compute */
pthread_mutex_lock(&shared);          /* publish state: the shared lock */
spin_us(20);
pthread_mutex_unlock(&shared);
TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, _NTO_TRACE_USERFIRST + 2, cycle, 0); /* done */
```

The program runs three threads:

- **ctrl** (tid 2, priority 50): the loop above, deadline 500 µs.
- **logger** (tid 3, priority 10): holds `shared` for ~300 µs every 10 ms.
- **telem** (tid 4, priority 30): 700 µs of unrelated work, woken while the logger holds the lock.

Every thread pins itself to CPU 0 with `ThreadCtl(_NTO_TCTL_RUNMASK, ...)` and sets a `SCHED_FIFO` priority.

Build it from the repository directory and add it to the image's data partition:

```
qcc -Vgcc_ntox86_64 -O2 -Wall -o rtdemo demo/rtdemo.c
echo "[uid=0 gid=0 perms=0755] opt/rtdemo=$PWD/rtdemo" >> ~/qnx-vm/local/snippets/data_files.custom
(cd ~/qnx-vm && mkqnximage --build)
```

## Plant the regression
Duration: 2:00

QNX mutexes use priority inheritance by default. Code ported from elsewhere often loses it, for example by setting a
protocol explicitly or using a semaphore as a lock. The `--no-pi` flag does exactly that:

```c
pthread_mutexattr_setprotocol(&ma, no_pi ? PTHREAD_PRIO_NONE : PTHREAD_PRIO_INHERIT);
```

Without inheritance this can happen: the logger (10) holds the lock, ctrl (50) wants it and blocks, telem (30)
becomes ready and preempts the logger, and ctrl waits for telem's whole job although telem has nothing to do with
the lock.

## Trace it
Duration: 4:00

Boot the image and, in the QNX shell, record 3 s of wide-mode kernel events while the program runs for 2 s:

```
tracelogger -w -s 3 -f /tmp/nopi.kev & sleep 1; /data/opt/rtdemo --seconds 2 --no-pi; wait
```

Copy `/tmp/nopi.kev` to the host (scp if your image has networking, or `scripts/qnx_serial.py --fetch` over the serial
console; `scripts/capture.sh nopi --no-pi` does the build, boot, trace and copy in one command).

Now read one inversion by hand. These lines are from `tests/real/tcg/nopi.txt.gz` (`zcat` it, or run
`traceprinter -f nopi.kev` on yours; timestamps, CPU and policy fields trimmed). Thread 2 is ctrl, 3 the logger, 4 telem.
In this cycle ctrl waited for the lock while telem ran, and finished after its deadline:

```
THREAD   :THMUTEX    pid:585746 tid:2 priority:50   <- ctrl blocks on the shared mutex
THREAD   :THRUNNING  pid:585746 tid:4 priority:30   <- telem runs, although ctrl (50) is waiting
THREAD   :THSEM      pid:585746 tid:4 priority:30   <- telem finishes its job and blocks
THREAD   :THRUNNING  pid:585746 tid:3 priority:10   <- only now the lock holder runs, still at priority 10
KER_CALL :SYNC_MUTEX_UNLOCK/81                      <- it releases the lock
THREAD   :THREADY    pid:585746 tid:2 priority:50   <- ctrl is ready again
THREAD   :THRUNNING  pid:585746 tid:2 priority:50
USREVENT :EVENT:2    , d0:0x000002e8                <- cycle 744 done
```

The kernel recorded the cause directly: ctrl waited in `THMUTEX` while an unrelated, lower-priority thread ran.

## Gate it
Duration: 3:00

Reading traces by hand doesn't scale. Let the gate read it. qgate decodes the binary `.kev` itself (no SDP needed on
the CI runner) or takes `traceprinter` text:

```
python3 -m qgate.cli check nopi.kev -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu \
  --junit junit.xml --html report.html; echo "exit $?"
```

`exit 1`: the build fails. `junit.xml` shows the failed checks in any CI system, and `report.html` (one file, no
JavaScript) zooms in on the worst failing window: ctrl in red (`MUTEX`) while telem runs and the lock holder waits.
This one is the committed capture `tests/real/video/nopi.txt.gz`:

![qgate report for a no-PI run: ctrl blocked on the mutex while telem runs](img/report-nopi.png)

## Fix it
Duration: 3:00

Remove the explicit protocol, or set `PTHREAD_PRIO_INHERIT`, rebuild, and trace the default run (`rtdemo --seconds 2`).
The same moment now looks like this (from `tests/real/tcg/good-1.txt.gz`):

```
KER_CALL :SYNC_MUTEX_LOCK/80                        <- ctrl asks for the lock; the logger holds it
THREAD   :THREADY    pid:585746 tid:3 priority:50   <- the logger inherits ctrl's priority (it was 10)
THREAD   :THMUTEX    pid:585746 tid:2 priority:50   <- ctrl waits for the lock...
THREAD   :THRUNNING  pid:585746 tid:3 priority:50   <- ...and the holder runs at 50, so telem (30) can't cut in
KER_CALL :SYNC_MUTEX_UNLOCK/81                      <- the logger releases the lock
THREAD   :THREADY    pid:585746 tid:2 priority:50   <- ctrl is ready again
```

The kernel boosts the lock holder to the priority of its highest waiter, so ctrl waits only for the logger's own
critical section. Run `qgate check` again: both inversion checks report 0 µs and the gate exits `0`.

![qgate report for the fixed run: every check passes](img/report-pi.png)

## Hide it behind a server
Duration: 2:00

In a QNX system a high-priority thread rarely waits on a mutex itself. It sends a message to a server, and the server
waits on the mutex. Run `rtdemo --via-server --no-pi`: ctrl now publishes its state with `MsgSend()` to a "store"
thread that takes the lock. QNX runs the store at ctrl's priority (message-driven priority inheritance), but the
logger is still not boosted:

```
python3 -m qgate.cli check tests/real/tcg/via-server-nopi.txt.gz -c examples/rtdemo.toml -b examples/rtdemo-baseline.json --platform qemu
```
```
INFO  ctrl wake-up latency p99: [qemu: reported only] ‹t› (baseline ‹t›)
INFO  ctrl deadline misses (‹t›): [qemu: reported only] 43 misses > limit 0 misses
PASS  ctrl priority inversion: 0 us
FAIL  ctrl blocking chain inversion: ‹t› > limit 0 us; 156 window(s), longest ‹t›: ctrl(50) -REPLY-> store(50) -MUTEX-> logger(10) READY while telem(30) ran
PASS  client MsgSend round trip p50: ‹t› (baseline ‹t›)
exit 1
```

ctrl is blocked in `REPLY`, not `MUTEX`, so a check that watches ctrl's mutex waits sees nothing. The
`blocking_chain` check follows the chain through the kernel trace: `MsgReceive` tells it which server thread got
ctrl's message, `SyncMutexUnlock` tells it who held the mutex, and the trace's own priorities tell it that a
lower-priority thread ran while the end of the chain was ready to run.

![qgate report for the via-server run: ctrl in REPLY, the store in MUTEX, telem running](img/report-chain.png)

## Catch a Send/Reply deadlock
Duration: 1:00

Message passing has its own classic bug. Server A sends to server B while B sends to A (or a longer ring): every
thread in the ring is blocked in `SEND` or `REPLY` on the next one, forever, and nothing in the kernel breaks it.
qgate's `deadlock` check rebuilds the wait-for graph of every process from the same kernel trace, so it needs no thread
names at all. Run it on two committed captures of `qfaults deadlock --nodes 6` ([`demo/qfaults.c`](../demo/qfaults.c)).
The parent `qfaults` process forks six node processes, one server thread each, and chains them by `MsgSend()`:
node 0 (pid 938003 in the broken capture) sends to node 1 (938005), node 1 to node 2 (938006), and so on to node 5
(938009). In the broken build node 5 reports back to node 0 with `MsgSend()` while node 0 is still waiting for node 1's
reply; the fixed build reports with `MsgSendPulse()`, which never blocks:

```
python3 -m qgate.cli check tests/real/faults/deadlock-broken-09.txt.gz -c examples/deadlock.toml --platform qemu; echo "exit $?"
python3 -m qgate.cli check tests/real/faults/deadlock-fixed-09.txt.gz  -c examples/deadlock.toml --platform qemu; echo "exit $?"
```
```
FAIL  no Send/Reply deadlock: ‹t› > limit 0 us; 1 deadlock(s) from ‹t› (still deadlocked at end of trace): qfaults[938003]/t1 -REPLY-> qfaults[938005]/t1 -REPLY-> qfaults[938006]/t1 -REPLY-> qfaults[938007]/t1 -REPLY-> qfaults[938008]/t1 -REPLY-> qfaults[938009]/t1 -SEND-> qfaults[938003]/t1
exit 1
PASS  no Send/Reply deadlock: 0 us
exit 0
```

The ring is printed hop by hop, node 0 to node 5 and back. In the fixed trace the check followed 5,468 messages (every process, the six nodes
included) and found no ring. A server that defers its reply while it waits in `MsgReceive()` never counts: a thread is
deadlocked only if everything it waits for is itself blocked in the ring.

## Optional: let a model write the fix, let the gate judge it
Duration: 3:00

A failing gate already knows more than "it failed": it knows who waits for whom. Print what qgate would hand a
language model for the AB-BA lock-order capture (no API key needed, nothing is sent):

```
python3 -m qgate.cli explain tests/real/faults/lockorder-broken-01.txt.gz -c examples/lockorder.toml --platform qemu \
  --patch --prompt-only
```
```
Wait-for graph in the middle of the worst window of 'no deadlock (mutexes or Send/Reply)' (who waits for whom):
  qfaults/t1 (prio 30) is NANOSLEEP
  qfaults/t2 (prio 21) waits for mutex M2, held by qfaults/t3 (prio 21) which is MUTEX
  qfaults/t3 (prio 21) waits for mutex M1, held by qfaults/t2 (prio 21) which is MUTEX
```

That is the deadlock in one look: two threads, two mutexes, each holding what the other wants. The owner of each
mutex comes from the owner word the kernel logs with `SyncMutexLock()`. With `QGATE_LLM_KEY` set (any OpenAI-compatible
endpoint), add `--source demo/qfaults.c --no-comments --apply patched/` and the model answers with exact
find/replace edits, which qgate checks apply before writing `patched/qfaults.c`.

A suggestion is not a fix. `scripts/fix_loop.py` closes the loop with nobody in it: it applies the model's edits,
rebuilds with `qcc`, runs the program three times on QNX 8.0 in QEMU, gates every trace, checks the program still does
its work, and feeds any red result back to the model for another try:

```
QGATE_LLM_KEY=... python3 scripts/fix_loop.py --work /tmp/fixloop --only lockorder
```

Only the re-trace counts, never the model's own claim. On 10 bugs (3 written after the first runs), gemini-3-flash-preview got
9 green on the first patch and 10 within three; one of its patches raised a thread to the disk driver's priority, and the gate caught
that on QNX 8.0 ([all runs](../bench/fixloop/README.md)).

## Keep it fixed in CI
Duration: 2:00

Record a few known-good runs, make a baseline (the median per metric), and check every new capture against it:

```
python3 -m qgate.cli baseline good1.kev good2.kev good3.kev -c examples/rtdemo.toml -o baseline.json
python3 -m qgate.cli check new.kev -c examples/rtdemo.toml -b baseline.json --platform qemu --junit junit.xml
```

Under plain QEMU, wall-clock numbers (wake-up latency, deadline misses) move from run to run, so the config marks them
`on = "hardware"`: reported, never failing the build. The inversion checks come from the order of kernel events, which
emulation speed doesn't change, so they are enforced everywhere.

Want wall-clock checks in QEMU too? Boot with `-icount shift=0,sleep=off,align=off`
(`QGATE_ICOUNT=shift=0,sleep=off,align=off QGATE_SETTLE=20 scripts/capture.sh ...`). The guest clock then follows the
instruction count, not the host clock. In five identical runs the `MsgSend` median came out identical every time and no run missed a deadline, while plain QEMU varied from run to run (`tests/real/`; `scripts/spread.py` prints the values). Use `--platform qemu-icount` and a baseline captured the same way.

To run the gate in your own pipeline (any CI system: five lines of shell, Python 3.11+, nothing to install), put the
trace your pipeline captured in `$TRACE` and your config and baseline next to your code:

```
git clone --depth 1 --branch v1.0.0 https://github.com/swiftbotlabs/qnx-qgate .qgate   # the release; or pin a commit
export PYTHONPATH="$PWD/.qgate"
python3 -m qgate.cli check "$TRACE" -c qgate.toml -b baseline.json --platform qemu \
  --junit qgate-junit.xml --html qgate-report.html
# exit 0 = pass; 1 = a check failed and 2 = a check could not be evaluated: both fail the job
```

On GitHub Actions the same gate is one step, pinned to the release: `uses: swiftbotlabs/qnx-qgate@v1` with
`trace`, `config`, `baseline` and `platform` inputs (see the README).

No Python on the runner? The repository's `Dockerfile` (`python:3.11-slim`) packages the same thing:
`docker build -t qgate .qgate && docker run --rm qgate` runs qgate's own CI on its committed QNX 8.0 captures (exit 0).

Tip: the SDP host tools are x86_64 Linux binaries. On an ARM64 Linux host they also run under `qemu-user` (binfmt),
which is how this codelab was tested.

## What you learned
Duration: 1:00

- How to build and boot a QNX 8.0 image in QEMU with `mkqnximage`, and get files on and off it.
- How `tracelogger` and `traceprinter` expose scheduling decisions: `THMUTEX`, `THREPLY`, `THRUNNING`, priorities and
  your own user events.
- What an unbounded priority inversion looks like in a kernel trace, directly and through a message-passing server,
  and how priority inheritance prevents both.
- How a Send/Reply deadlock ring shows up (every thread `SEND`- or `REPLY`-blocked on the next), and why the fix is a
  pulse back instead of a message.
- Why CI on an emulator should gate on causal facts, and how `-icount` makes timing checks repeatable there too.

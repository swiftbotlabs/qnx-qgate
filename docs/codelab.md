---
title: Catch a priority inversion in a QNX 8.0 app with the kernel trace
description: Run QNX 8.0 in QEMU, break a real-time app on purpose, read the inversion in the kernel trace, fix it, and gate it in CI.
---

<!-- codelab metadata: id qnx-priority-inversion-kernel-trace · categories QNX, Real-time, Debugging · ~34 min -->

# Catch a priority inversion in a QNX 8.0 app with the kernel trace

## What you'll build
Duration: 2:00

A small real-time program for QNX 8.0 with a 1 kHz control loop, a logger that shares the loop's mutex, and a busy
telemetry thread. You will:

1. Run it on QNX 8.0 in QEMU (no board, no KVM needed).
2. Break it on purpose so it suffers an **unbounded priority inversion**.
3. Record the instrumented kernel's trace and **read the inversion line by line**.
4. Fix it with priority inheritance and see the fix in the trace.
5. Turn the check into a CI gate that keeps it fixed.

What you need: a Linux host (x86_64; ARM64 works too, see the last step), QNX SDP 8.0 with a free
[QNX Everywhere](https://qnx.software/en/developers/get-started/qnx-everywhere) licence, `qemu-system-x86_64`, Python 3.11+.

## Set up QNX 8.0 in QEMU
Duration: 6:00

Install the SDP 8.0 baseline from the QNX Software Center, plus the `mkqnximage` host tool. Then source the environment:

```
source ~/qnx800/qnxsdp-env.sh
mkdir -p ~/qnx-vm && cd ~/qnx-vm
mkqnximage --type=qemu --arch=x86_64 --noprompt --ssh-ident=none --cpu=1 --ram=512M --graphics=no
```

One CPU keeps the experiment honest: on a single core, thread priorities alone decide who runs.
`mkqnximage` builds a bootable image with the instrumented kernel (`procnto-smp-instr`) and `tracelogger` in
about a minute or less.

Boot it with a serial console:

```
qemu-system-x86_64 -accel tcg -cpu max -smp 1 -m 512M -nographic \
  -drive file=output/disk-qemu.vmdk,if=ide -kernel output/ifs.bin -serial mon:stdio
```

Wait for `Startup complete`, then check with `uname -a` (`QNX noname 8.0.0 ... x86pc x86_64`). Quit QEMU with Ctrl-A then X.

## Write the program
Duration: 6:00

Get [`demo/rtdemo.c`](../demo/rtdemo.c). The parts that matter:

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

| thread | priority | what it does |
|---|---|---|
| ctrl | 50 | the loop above, deadline 500 µs |
| logger | 10 | holds `shared` for ~300 µs every 10 ms |
| telem | 30 | 700 µs of unrelated work, woken while the logger holds the lock |

Every thread pins itself to CPU 0 with `ThreadCtl(_NTO_TCTL_RUNMASK, ...)` and sets `SCHED_FIFO` priority.

Build it and add it to the image's data partition:

```
qcc -Vgcc_ntox86_64 -O2 -Wall -o rtdemo rtdemo.c
echo "[uid=0 gid=0 perms=0755] opt/rtdemo=$PWD/rtdemo" >> ~/qnx-vm/local/snippets/data_files.custom
(cd ~/qnx-vm && mkqnximage --build)
```

## Break it
Duration: 3:00

QNX mutexes use priority inheritance by default. Code ported from elsewhere often loses it, for example by setting a
protocol explicitly or using a semaphore as a lock. Our `--no-pi` flag does exactly that:

```c
pthread_mutexattr_setprotocol(&ma, no_pi ? PTHREAD_PRIO_NONE : PTHREAD_PRIO_INHERIT);
```

Without inheritance, this can happen: the logger (10) holds the lock, ctrl (50) wants it and blocks, telem (30)
becomes ready and preempts the logger, and ctrl waits for telem's whole job even though telem has nothing to do with
the lock.

## Trace it
Duration: 5:00

Boot the image and, in the QNX shell, record 3 s of wide-mode kernel events while the program runs for 2 s:

```
tracelogger -w -s 3 -f /tmp/nopi.kev & sleep 1; /data/opt/rtdemo --seconds 2 --no-pi; wait
```

Copy `/tmp/nopi.kev` to the host (scp if the image has networking, or our `scripts/qnx_serial.py --fetch` over the serial
console) and print it:

```
traceprinter -f nopi.kev -o nopi.txt
```

Now read one inversion by hand. Thread 2 is ctrl, 3 is the logger and 4 is telem. These lines come from a real capture:

```
THREAD :THMUTEX    pid:602124 tid:2 priority:50   <- ctrl blocks on the shared mutex
THREAD :THRUNNING  pid:602124 tid:4 priority:30   <- telem runs, although ctrl (50) is waiting
THREAD :THSEM      pid:602124 tid:4 priority:30   <- telem finishes and blocks
THREAD :THRUNNING  pid:602124 tid:3 priority:10   <- only now the lock holder runs, still at priority 10
THREAD :THREADY    pid:602124 tid:2 priority:50   <- lock released, ctrl ready again
USREVENT :EVENT:2  , d0:0x0000000a                 <- cycle 10 done
```

The kernel recorded the cause directly: ctrl waited in `THMUTEX` while an unrelated, lower-priority thread ran.

## See it in a report
Duration: 4:00

Reading traces by hand doesn't scale. Install [qgate](../README.md) and run its check:

```
pip install .
qgate check nopi.txt -c examples/rtdemo.toml --platform qemu --html report.html
```

![qgate report for the no-PI run](img/report-nopi.png)

The timeline zooms to the first failing window: ctrl in red (`MUTEX`) while telem runs.

## Fix it
Duration: 3:00

Remove the explicit protocol, or set `PTHREAD_PRIO_INHERIT`, rebuild, and trace the default run. The same moment
now looks like this:

```
THREAD :THREADY    pid:602124 tid:3 priority:50   <- the logger has inherited ctrl's priority
THREAD :THMUTEX    pid:602124 tid:2 priority:50   <- ctrl waits for the lock...
THREAD :THRUNNING  pid:602124 tid:3 priority:50   <- ...and the holder runs at 50, so telem (30) can't cut in
```

With inheritance, the kernel boosts the lock holder to the highest priority among its waiters, so ctrl waits at most
for the logger's own critical section. Run `qgate check` again: the inversion check reports 0 µs and passes.

![qgate report for the fixed run](img/report-pi.png)

## Keep it fixed in CI
Duration: 4:00

Record a few known-good runs and make a baseline (the median per metric):

```
qgate baseline good1.txt good2.txt good3.txt -c examples/rtdemo.toml -o baseline.json
qgate check new.txt -c examples/rtdemo.toml -b baseline.json --platform qemu --junit junit.xml
```

Under QEMU, wall-clock numbers (wake-up latency, deadline misses) vary from run to run, so the config marks them
`on = "hardware"`: in a QEMU run they are reported but never fail the build. The inversion check comes from the order
of kernel events, which emulation speed doesn't change, so it is enforced everywhere. In our captures it was 0 in every
default run and non-zero in every `--no-pi` run.

Tip: the SDP host tools are x86_64 Linux binaries. On an ARM64 Linux host they also run under `qemu-user` (binfmt), which
is how this codelab was tested.

## What you learned
Duration: 1:00

- How to build and boot a QNX 8.0 image in QEMU with `mkqnximage`, and get files on and off it.
- How `tracelogger` and `traceprinter` expose scheduling decisions: `THMUTEX`, `THRUNNING`, priorities and your own
  user events.
- What an unbounded priority inversion looks like in a kernel trace, and how priority inheritance prevents it.
- Why CI on an emulator should gate on causal facts and leave wall-clock timing to hardware.

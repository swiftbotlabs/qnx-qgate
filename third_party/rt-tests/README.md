# rt-tests on QNX 8.0: third-party code qgate is validated on

[rt-tests](https://git.kernel.org/pub/scm/utils/rt-tests/rt-tests.git) is the Linux real-time community's test suite
(GPL-2.0). qgate is checked against eight of its programs, built **from source** for QNX 8.0 x86_64 with the SDP's `qcc`:

- **pi_stress**: groups of low/medium/high-priority threads that force the classic priority-inversion pattern on a
  priority-inheriting mutex, thousands of times a second.
- **cyclictest**: the standard timer wake-up latency benchmark.
- **pmqtest** and **hackbench**, unmodified, as a workload with no planted bug: POSIX message queues between
  real-time thread pairs, next to 20 threads moving data through pipes (`hackbench -p -T`; linked with `-lsocket`).
- **ptsematest**, **sigwaittest**, **signaltest** and **rt-migrate-test**, unmodified, as more workloads with no
  planted bug (`bench/scenarios/clean-workloads.txt`): mutexes handed between thread pairs, signals between thread
  pairs and round a ring, and busy real-time tasks released from a barrier. svsematest is not built: QNX 8.0 declares
  the SysV semaphore calls but no SDP library implements them.

Nothing from rt-tests is stored here. `build.sh` takes the release tarball (`rt-tests-2.11.tar.xz` from
https://mirrors.edge.kernel.org/pub/linux/utils/rt-tests/, sha256 checked), builds it unmodified with the QNX glue in
this directory, and also builds the one regression we plant:

| file | what it is | licence |
|---|---|---|
| `qnx_compat.h`, `qnx_compat.c` | CPU-affinity calls on `ThreadCtl(_NTO_TCTL_RUNMASK)`, `gettid`, names of Linux-only policies | Apache-2.0 (qgate) |
| `qnx_numa.c`, `include/numa.h` | the libnuma calls cyclictest makes, for one NUMA node | Apache-2.0 (qgate) |
| `qnx_rtsched.c`, `include/sys/syscall.h` | `sched_setattr` (SCHED_DEADLINE, Linux-only) returns ENOSYS | Apache-2.0 (qgate) |
| `qnx_getcpu.c`, `include/utmpx.h`, `include/linux/unistd.h` | `get_cpu()` on `SchedGetCpuNum()` and two empty Linux headers, for pmqtest | Apache-2.0 (qgate) |
| `include/sys/prctl.h` | an empty Linux header signaltest includes and uses nothing from | Apache-2.0 (qgate) |
| `pi_stress-no-pi.patch` | the **bad build**: the group mutex loses priority inheritance (`PTHREAD_PRIO_NONE`) | GPL-2.0-or-later |

Port notes: cyclictest runs in its default `clock_nanosleep` mode (its POSIX-timer mode `-x` needs Linux
`SIGEV_THREAD_ID` and is not supported). It warns that `/dev/cpu_dma_latency` and "high resolution timers" are absent;
both are Linux knobs.

What qgate found on them is in [`../../bench/RESULTS.md`](../../bench/RESULTS.md); the one that matters most: the
no-PI pi_stress build **runs to completion and reports success on QNX** (exit 0, no watchdog), while qgate fails it
from the kernel trace with thousands of inversion windows. pi_stress's own detector only sees deadlocks; on one CPU the
missing inheritance shows up as bounded inversions, which only the trace reveals.

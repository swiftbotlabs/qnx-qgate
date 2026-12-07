| bug planted | gate check(s) | broken builds caught | fixed builds flagged | platform |
|---|---|---|---|---|
| Send/Reply ring (K = 2..6 processes) | `no Send/Reply deadlock` | **10/10** | **0/10** | qemu |
| interrupt handler below a CPU load | `handler missed interrupts` | **10/10** | **0/10** | qemu |
| pulse consumer slower than producer | `consumer keeps up with its pulses` | **10/10** | **0/10** | qemu |
| rt-tests pi_stress, mutex without priority inheritance | `high priority inversion`, `high blocking chain inversion` | **10/10** | **0/10** | qemu |
| rt-tests cyclictest priority below a CPU load | `timer interrupt -> cyclictest thread, max` | **10/10** | **0/10** | qemu-icount |
| rtdemo --no-pi, direct and behind a server | `ctrl priority inversion`, `ctrl blocking chain inversion` | **10/10** | **0/10** | qemu |
| two mutexes taken in opposite orders (AB-BA) | `no deadlock (mutexes or Send/Reply)` | **10/10** | **0/10** | qemu |

## Unmodified workloads, no planted bug: false-positive count

Five unmodified rt-tests 2.11 workloads (six programs, built from the release by `third_party/rt-tests/build.sh`), each
re-traced 5 times under plain QEMU TCG and 5 times under QEMU `-icount`, every run gated with its config. Exit 0 = clean
pass, exit 1 = false positive, exit 2 = the gate could not judge the run (never counted as a pass). Scenarios:
`bench/scenarios/pmqtest-hackbench.txt`, `bench/scenarios/clean-workloads.txt`; per-run detail:
`bench/workload-pmqtest-hackbench.md`, `bench/clean-workloads.json` (`python3 bench/clean_count.py`).

| workload | config | TCG: pass / FP / not judged | -icount: pass / FP / not judged |
|---|---|---|---|
| pmqtest + hackbench (POSIX message queues next to 20 pipe threads) | `examples/pmqtest-hackbench.toml` | 5 / 0 / 0 | 4 / 0 / 1 |
| ptsematest (mutex handed between thread pairs) | `examples/ptsematest.toml` | 5 / 0 / 0 | 5 / 0 / 0 |
| sigwaittest (thread pairs signalling each other) | `examples/sigwaittest.toml` | 5 / 0 / 0 | 5 / 0 / 0 |
| signaltest (two threads passing SIGUSR1 round) | `examples/signaltest.toml` | 5 / 0 / 0 | 5 / 0 / 0 |
| rt-migrate-test (three busy tasks, priorities 60-62) | `examples/rt-migrate-test.toml` | 5 / 0 / 0 | 5 / 0 / 0 |
| **all: 50 runs** | | **25 / 0 / 0** | **24 / 0 / 1** |

**0 false positives in 50 runs**; 49 clean passes and 1 run not judged (pmqtest+hackbench -icount run 04: its 2 s
trace window closed before the programs started, so the gate said exit 2 instead of passing an empty trace).
Every new run's trace covers its program from start to exit (6 s window). Wall-clock numbers in these runs describe
these programs under emulation only, not QNX performance.

What the runs found in qgate, each fixed with a test and a CI positive control:
- ptsematest's sender unlocks a mutex main locked; POSIX leaves that undefined and the QNX kernel refuses it
  (`SYNC_MUTEX_UNLOCK` returns -1, about 2,000 times a run). The deadlock check read each refused call as an owner word
  it could not decode and switched mutex edges off for the whole trace (still a pass, but blind to mutex rings). Refused
  unlocks are now skipped by the decode check; mutex edges stay on for all ten ptsematest runs.
- During process exit the kernel makes an already DEAD thread READY and RUNNING again; the wake-up latency check counted
  that as a 10.7 ms wake-up of rt-migrate-test's top task in a TCG run (reported only there, so no verdict changed).
  States after a thread's death are now ignored until a new thread takes the tid.

One look-alike remains by design: the simple `inversion` rule (victim waits on a mutex while a lower-priority thread
not marked `holder` runs) flags all ten ptsematest runs, because receiver #2 runs while receiver #0 waits on main's
mutex and main sleeps. Nobody is delayed (the holder is not READY), and the chain check, which follows the wait to the
holder, passes them. `examples/ptsematest-naive.toml` keeps that case in CI as a control expected to fail.
Not run: svsematest (QNX 8.0 declares SysV semaphores but no SDP library implements `semget`/`semop`/`semctl`), and the
Linux-only sched_deadline tests and hwlatdetect. Four -icount QEMU boots came up with a read-only data partition (no
`/tmp`, so no trace at all); those sessions were rerun and are not runs in the table.

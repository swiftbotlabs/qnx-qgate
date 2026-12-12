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
  that as a wake-up of rt-migrate-test's top task in a TCG run (reported only there, so no verdict changed).
  States after a thread's death are now ignored until a new thread takes the tid.

One look-alike remains by design: the simple `inversion` rule (victim waits on a mutex while a lower-priority thread
not marked `holder` runs) flags all ten ptsematest runs, because receiver #2 runs while receiver #0 waits on main's
mutex and main sleeps. Nobody is delayed (the holder is not READY), and the chain check, which follows the wait to the
holder, passes them. `examples/ptsematest-naive.toml` keeps that case in CI as a control expected to fail.
Not run: svsematest (QNX 8.0 declares SysV semaphores but no SDP library implements `semget`/`semop`/`semctl`), and the
Linux-only sched_deadline tests and hwlatdetect. Four -icount QEMU boots came up with a read-only data partition (no
`/tmp`, so no trace at all); those sessions were rerun and are not runs in the table.

## Eclipse Mosquitto: an upstream bug before and after its fix release

libmosquitto 2.0.20 calls `on_message` (and the connect, publish and disconnect handlers) with its internal
`callback_mutex` held; 2.0.21 releases it before the call. [`third_party/mosquitto/cbswap.c`](../third_party/mosquitto/cbswap.c)
is one threaded client source, linked against each unmodified release by `third_party/mosquitto/build.sh`: its
network thread's `on_message` takes the application's lock; its control thread, one priority lower, switches the
handler with `mosquitto_message_callback_set()` while holding that lock. Broker and publisher: Mosquitto 2.0.23 (800
messages, one every 2 ms). 10 runs per release, interleaved, one QEMU session (plain TCG), 12-s trace window
([`scenarios/mosquitto-upstream.txt`](scenarios/mosquitto-upstream.txt)). Gate:
[`examples/lockorder.toml`](../examples/lockorder.toml) (deadlock check with mutex owners, no thread configuration).
Per-run detail: `bench/mosquitto-upstream-results.json` (`python3 bench/upstream_count.py DIR`).

| libmosquitto | runs | gate exit 0 / 1 / 2 | ring qgate names | cbswap's own result | raw-event cross-check: cbswap threads in MUTEX for 1 s or more |
|---|---|---|---|---|---|
| 2.0.20 (before) | 10 | 0 / **10** / 0 | `cbswap/t1 -MUTEX-> cbswap/t3 -MUTEX-> cbswap/t1` in all 10 | STALLED (exit 3) in all 10 | t1 and t3, in all 10 |
| 2.0.21 (after) | 10 | **10** / 0 / 0 | none | OK (exit 0) in all 10 | none, in all 10 |

In the 2.0.21 runs the two threads still contend for the application's lock (8 to 18 mutex waits with a known owner
per run, 13,186 to 13,441 messages paired per run); every wait ends. The client-library deadlock fix 2.0.21's changelog lists is
#3175, a signal handler in `mosquitto_sub -W` re-locking a mutex its own thread holds: a single-thread re-lock that
never reaches the kernel, so it is not claimed here (README).

## Eclipse Mosquitto on QNX 8.0

A real open-source project QNX users run, unmodified: the [Eclipse Mosquitto](https://mosquitto.org/) 2.0.23 MQTT
broker and its `mosquitto_pub` / `mosquitto_sub` clients, built from the mosquitto.org release tarball with Mosquitto's
own Makefiles and the SDP's `qcc` (glue and flags: [`third_party/mosquitto/`](../third_party/mosquitto/README.md)).
Each run: one broker (priority 10) and four clients on 127.0.0.1, so every socket call is a `MsgSend()` to io-sock,
QNX 8.0's network stack: a priority-10 logger subscribed to `log/bulk`, a priority-10 publisher sending it 300 messages,
and a control pair on `ctl/speed` (QoS 1, 100 messages, one every 20 ms) at the priorities in the table. 13-s trace
window, broker stopped after 12 s ([`scenarios/mosquitto.txt`](scenarios/mosquitto.txt),
[`scenarios/mosquitto-iosock40.txt`](scenarios/mosquitto-iosock40.txt)). Every program exited 0 in all 30 runs (all
messages delivered). Gate configs: [`examples/mosquitto.toml`](../examples/mosquitto.toml),
[`examples/mosquitto-below.toml`](../examples/mosquitto-below.toml). Per-run detail: `bench/mosquitto-results.json`
(`python3 bench/mosquitto_count.py`).

| layout | control sub / pub priority | io-sock priority | QEMU | runs | gate exit 0 / 1 / 2 | sub calls to io-sock where a thread below 30, outside io-sock, ran before io-sock took the call (raw-event cross-check) |
|---|---|---|---|---|---|---|
| above | 30 / 25 | 21 (default) | TCG | 5 | 0 / **5** / 0 | 8, 10, 11, 2, 32 of 836-838 |
| above | 30 / 25 | 21 (default) | -icount | 5 | 0 / **5** / 0 | 4, 18, 1, 2, 0 of 829-838 |
| below | 20 / 15 | 21 (default) | TCG | 5 | **5** / 0 / 0 | 0 of 837-838 |
| below | 20 / 15 | 21 (default) | -icount | 5 | **5** / 0 / 0 | 0 of 837-838 |
| iosock40 | 30 / 25 | 40 (`qnx.priority="40"`) | TCG | 5 | **5** / 0 / 0 | 0 of 837-838 |
| iosock40 | 30 / 25 | 40 (`qnx.priority="40"`) | -icount | 5 | **5** / 0 / 0 | 0 of 837-838 |

**What qgate reports.** In every "above" run both control clients fail the blocking-chain check, and only there:
- The chain check followed 998 to 1,032 of the control subscriber's 1,024 to 1,033 waits per run, 805 to 839 of them
  into io-sock (the rest: disk and process-manager calls while the programs load). Windows per run: 917 to 1,065.
- What it shows: io-sock's threads run at their own priority, 21, also while they hold a priority-30 client's call
  (in each "above" run, at least 99.99% of io-sock's thread events carry priority 21). So when the subscriber calls
  io-sock, the io-sock thread that takes the call waits READY at 21 behind io-sock's other work for the priority-10
  clients and, in 8 of 10 runs, behind the priority-25 publisher, a thread with no
  part in the subscriber's work: a three-priority inversion through a server.
- One such call in `tests/real/thirdparty/mosquitto-above-tcg-03.txt.gz`, decoded (events in trace order; times left out, see the README's licence note):

  ```
  COMM   SND_MESSAGE    io-sock              rcvid 0x00000007    <- ctl subscriber (30) calls io-sock
  THREAD THREADY        io-sock              tid 34 prio 21      <- the thread that will take it: READY at 21
  THREAD THREPLY        mosquitto_sub(ctl)   tid 1 prio 30
  THREAD THRUNNING      mosquitto_pub(ctl)   tid 1 prio 25       <- the priority-25 publisher runs
  COMM   SND_MESSAGE    io-sock              rcvid 0x0000000b    <- and its own call is served first
  THREAD THRUNNING      io-sock              tid 23 prio 21
  THREAD THRUNNING      mosquitto_pub(ctl)   tid 1 prio 25
  THREAD THRUNNING      io-sock              tid 24 prio 21
  THREAD THRUNNING      io-sock              tid 34 prio 21
  COMM   REC_MESSAGE    io-sock              rcvid 0x00000007    <- io-sock takes the subscriber's call
  ```
- It is a finding about this deployment, not a bug claim against Mosquitto or io-sock: clients that run above io-sock's
  priority get their socket calls served at io-sock's priority. Both ways out pass the gate in all 10 runs each: keep
  the clients at or below io-sock ("below"), or start io-sock above them with its own tunable (`io-sock -o
  config=FILE`, `qnx.priority="40"`; "iosock40", mkqnximage snippets in `third_party/mosquitto/iosock-prio40/`).
  The cross-check column comes from the raw events, not from qgate's chain code, and agrees: such calls occur only
  in "above". Wall-clock numbers here describe these programs under emulation, not QNX or Mosquitto performance.
- **No deadlock, after real work.** The whole-system Send/Reply and mutex deadlock check passed in all 30 runs, after
  pairing 9,895 to 15,944 messages per run.

**What the runs found in qgate (all fixed on this branch, each with a test and a CI positive control).** Gated with
the previous qgate (`main`, 085f965), the same 30 runs give the wrong answer twice over:
- **It judged the wrong process.** Two processes run `mosquitto_sub` (and two `mosquitto_pub`); a selector took the
  first one in the trace. In all 10 "above" runs that was the priority-10 logger, not the priority-30 control client,
  so 9 of the 10 passed. Now `prio` picks the process whose thread runs at that priority, and a name that still
  matches several processes is an error (exit 2), never a guess.
- **A deadlock that was not.** In one "below" run the deadlock check reported `qrun -SEND-> qrun`: qrun
  writing its exit line to stderr, a `dup2()` copy (the shell's `2>&1`) of its log file's connection. `ConnectAttach`
  logs a dup2 with `_NTO_COF_DUP2` and the source connection in `chid`; qgate read it as an attach to a channel of
  the process itself. Dup2 copies now take the source connection's server. This capture is
  `tests/real/thirdparty/mosquitto-below-tcg-02.txt.gz`.
- **Chain edges through a server like io-sock.** The chain check took a client's server thread from the server's
  receive only, so a call still waiting to be received had no edge (or the edge of the client's previous call), and a
  server thread that went back to `MsgReceive()` without replying (a deferred reply, which io-sock does for every
  blocking `recv`/`poll`) stayed in the chain. Now a `MsgSend()` is bound to the server thread the kernel wakes (or
  runs) for it, and the edge is dropped when that thread returns to `MsgReceive()`. The 240 chain results on the 40
  captures committed before this section are unchanged. The check now reports how many of the victim's waits it
  followed and where (`min_waits_followed` makes too few an error).

Not covered: data a subscriber waits for has no kernel edge back to the broker (the subscriber waits on io-sock; the
broker's write reaches io-sock later), so the chain stops at io-sock. Each Mosquitto program ran as one thread, so
none of the 7 to 74 mutex waits per run with a known owner is inside Mosquitto: its locks were never contended here. One -icount
boot came up with a read-only data partition (no `/tmp`); that session was rerun and is not in the table.

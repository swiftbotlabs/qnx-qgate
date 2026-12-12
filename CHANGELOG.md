# Changelog

## Unreleased
- An upstream bug before and after its fix release: `third_party/mosquitto/cbswap.c`, one threaded MQTT client linked
  against libmosquitto 2.0.20 (runs handlers with `callback_mutex` held) and 2.0.21 (releases it first), both
  unmodified; `third_party/mosquitto/build.sh` now takes the 2.0.20, 2.0.21 and 2.0.23 tarballs (sha256 each).
  20 runs (`bench/scenarios/mosquitto-upstream.txt`, `bench/upstream_count.py`): 2.0.20 gate fails 10/10 with the
  two-thread MUTEX ring named, 2.0.21 0/10; raw-event cross-check agrees. Two captures, `tests/test_mosquitto_upstream.py`,
  a CI positive control (mutex owners ignored -> the 2.0.20 ring is not found -> tests fail).
- QNX 8.0 aarch64le, on QEMU's emulated `virt` machine (GICv3, Cortex-A57, TCG; not a board): `QGATE_ARCH=aarch64le
  scripts/capture.sh`, `scripts/retrace.py --arch aarch64le` (refuses a program built for the other architecture),
  `scripts/qnx_serial.py --arch aarch64le`; x86_64 stays the default with the same QEMU command line. 46 runs, gate
  unchanged: rtdemo `--no-pi` 13/13 broken caught, 0/13 fixed flagged; Send/Reply ring 10/10 and 0/10
  (`bench/aarch64le-results.json`); 10 captures in `tests/real/aarch64le/`, `tests/test_real_aarch64.py`.
- `.kev` decoder: `ThreadDestroy()`'s priority was read from the thread-id word (x86_64 captures had both 0; an
  aarch64le one showed `priority:-1`). Fixed in `qgate/kevtable.py`, tested in `tests/test_kev.py`; 0 of 46 aarch64le
  captures differ from `traceprinter` (`bench/kev-crosscheck-aarch64le.json`).
- `qgate/kev.py`: qgate decodes the binary `.kev` kernel trace itself, so `qgate check trace.kev` needs no SDP and no
  `traceprinter` (`QGATE_TRACEPRINTER` keeps the old route). `scripts/kev_crosscheck.py` compares it with `traceprinter`
  on events, every parameter a check reads, and every verdict: no difference on 464 captures
  (`bench/kev-crosscheck.json`). `tests/test_kev.py` tests it on synthetic `.kev` files (no QNX files in the repo).
- `qgate explain`: hands a failed gate's chain, the worst window's kernel events, the command line and the source to
  any OpenAI-compatible model and prints the cause, a fix and the checks it should turn green; the verdict stays
  qgate's, and the re-trace decides. `scripts/explain_eval.py` grades it on the committed broken captures against the
  known fixes (`bench/explain/`); `tests/test_explain.py` (offline).
- `qgate check --no-times` (and `QGATE_OPTS=--no-times sh scripts/judge_check.sh`): verdicts, counts and chains without
  time values; `--html` too. README, codelab, report images, `bench/RESULTS.md` and the committed `bench/*.json`
  results now publish verdicts and counts, no latency figures (QNX licence 4.6(i)); your own runs print the full numbers.
- qgate on a real open-source QNX project, unmodified: Eclipse Mosquitto 2.0.23 (broker + MQTT clients) built from
  the mosquitto.org release with its own Makefiles (`third_party/mosquitto/`: build.sh with sha256, `qrun` launcher,
  broker config, io-sock priority-40 image snippets). 30 re-traced runs in three layouts (`bench/RESULTS.md`): control
  clients above io-sock's priority fail the chain check in 10/10 (io-sock serves their calls at its own 21); clients
  at or below io-sock, or io-sock started at 40, pass 10/10 each; no deadlock in 30. Three captures in
  `tests/real/thirdparty/`, `tests/test_mosquitto.py`, `bench/mosquitto_count.py` (with a raw-event cross-check).
- Same-name processes: a thread selector with `prio` picks the process whose thread runs at that priority; a name
  that still matches several processes is an error. Before, the first process was taken (and `sched_latency` mixed
  all of them): on Mosquitto that judged the priority-10 logger instead of the priority-30 control client.
- `blocking_chain`: a `MsgSend()` is bound to the server thread the kernel wakes (or runs) for it, and the edge is
  dropped when that thread goes back to `MsgReceive()` without replying (a deferred reply). The check reports the
  victim's waits and how many it followed, and where; `min_waits_followed` makes too few an error. The 240 chain
  results on the captures committed before are unchanged.
- Deadlock check: `ConnectAttach()` with `_NTO_COF_DUP2` (a `dup2()`, e.g. a shell's `2>&1`) copies the source
  connection's server instead of naming a channel of the process itself (a false deadlock on one Mosquitto
  run). The deadlock results on the captures committed before are unchanged.
- `scripts/retrace.py`: an argument `/data/opt/<file>` is packaged from `--bin` (configs, programs started through a
  wrapper); background programs' output is fetched too.

## 1.0.0 (2026-12-07)
- `blocking_chain` follows POSIX message queues (QNX 8.0 kernel queues): a thread in `MQ_RECEIVE` (or `MQ_SEND` on a
  full queue) waits for the threads of its process that have already sent on (received from) the same descriptor, which
  `MSG_QUEUE_SEND`/`MSG_QUEUE_RECEIVE` log. New `qfaults mqueue` (writer below a CPU load; fixed: writer at the
  reader's priority), `examples/mqueue.toml`, 10 re-traced runs (5/5 caught, 0/5 flagged; the previous release
  passed all 5 broken ones), two captures in `tests/real/faults/`, `tests/test_mqueue.py`, three CI positive controls,
  and the one-command check now runs 10 captures. Queues shared between processes: counted, not followed.
- `blocking_chain`: an intruder must not be below the chain end's priority. A thread below the end running while the
  end is READY is dispatch latency (seen in 2 of 5 fixed mqueue runs), not a design fault. The
  140-run bench gives the same verdicts as before.
- `blocking_chain`: `min_mq_waits` makes a trace with too few queue waits an error (exit 2), never a pass.
- Action pinned: `uses: swiftbotlabs/qnx-qgate@v1` (release v1.0.0). `gate.yml` also runs on pull requests and gates
  the build named in `ci/gated-build`.
- Codelab: step 1's list fixed; what the SDP install takes, from our install logs, outside the 30 minutes.
- Four more unmodified rt-tests workloads (ptsematest, sigwaittest, signaltest, rt-migrate-test): 40 runs, 0 false
  positives (50 runs with pmqtest + hackbench, 1 not judged). Fixes they found: refused mutex unlocks no longer switch
  mutex edges off; no wake-up latency is measured after a thread is dead. `ci/run.sh` now needs bash.

## Before 1.0.0
- `scripts/judge_check.sh`: one command, no SDP and no board, runs qgate on 8 committed real QNX 8.0 captures (rtdemo
  direct and behind a server, rt-tests pi_stress, a six-process Send/Reply ring; broken and fixed each) and exits 0 only
  if every exit code matches. A CI gate, plus a positive control (chain check blind to REPLY edges -> script fails).
  Expected output in the README, with the first commit and a link to the rt-tests patch.
- Codelab: the step 4 thread table is now a list (it read as loose words in text-only readers), and each step is
  "Step N. title" on its own line with a "Time:" line, so no heading runs into the step before it.
- Drop-in CI: `Dockerfile` (`python:3.11-slim` + `git` + `file`) runs `ci/run.sh` on the committed captures and is a
  ready `qgate` for your own traces; `.dockerignore` and a build-time guard keep QNX SDP output out of the image.
  A five-line "use qgate in your CI" shell snippet in the README and the codelab.
- `deadlock` check: mutexes too. A thread blocked in `SyncMutexLock()` waits for the owner the kernel logs with that
  call (low 16 bits of the owner word = owner tid, checked against every unlock in the trace; on a mismatch mutex edges
  are off and the message says so). AB-BA lock order and rings mixing mutexes and messages are found. New
  `qfaults lockorder`, `examples/lockorder.toml`, 20 re-traced runs (10/10 caught, 0/10 flagged; 140 runs in all),
  two captures in `tests/real/faults/`, synthetic look-alikes (contention, stale lock call, undecodable owner) and two
  CI positive controls. Soak: on 161 raw traces the verdict changed only on the 5 AB-BA runs then on disk;
  41,126 unlocks decode-checked, 0 mismatches.
- An unmodified third-party workload, no planted bug: rt-tests `pmqtest` + `hackbench` (`build.sh` builds both),
  10 re-traced runs (`bench/scenarios/pmqtest-hackbench.txt`, summary by `bench/workload.py` in
  `bench/workload-pmqtest-hackbench.{md,json}`), two captures in `tests/real/thirdparty/` with tests, and a CI positive
  control: counting a server waiting in `MsgReceive` as stuck must fail the capture's test.
- `deadlock` check: a trace with no Send/Reply traffic at all is an error (exit 2), not a pass; a pass now says how many
  messages and clients it examined.
- `scripts/qnx_serial.py`: QEMU is stopped on any exit, error or SIGTERM (a crash used to leave the guest running); a
  damaged fetch fails with rc 6 instead of a traceback, and the fetch markers no longer appear in the shell's echo of the
  command. `scripts/retrace.py --log` keeps the console session.
- Fix: `scripts/check_publishable.sh` passed every binary when `file` was not installed (as in `python:*-slim`); it
  now refuses to run without `file`, `zcat` or `stat`. `ci/run.sh` has a positive control for it (23 gates).

## 0.3.0 (2026-12-04)
- New causal checks, each with unit tests, real QNX 8.0 captures and a planted positive control in `ci/run.sh`:
  - `deadlock`: Send/Reply deadlock rings across processes, from the kernel trace alone, no thread config.
  - `irq_latency`: interrupt -> handler thread latency, overruns, and (for a periodic source) interrupts missed
    because the handler was still busy or waiting for the CPU.
  - `pulse_backlog`: a receiver that cannot keep up with its pulses (enforced: share still queued at the end).
- Third-party code built from source for QNX 8.0: rt-tests `pi_stress` and `cyclictest` (`third_party/rt-tests/`).
- Fix verified by re-trace: `bench/scenarios/` (120 runs), `bench/retrace_all.sh`, `bench/verdicts.py`,
  results in `bench/retrace-results.json` and `bench/RESULTS.md`.
- `scripts/retrace.py`: many builds traced in one QEMU boot; tracelogger at priority 40.
- `demo/qfaults.c`: planted deadlock, interrupt and pulse faults with fixed versions (HPET as the interrupt source).
- Fixes: `inversion` failed open (PASS) when the victim was absent from the trace; messages are paired by rcvid when
  `MsgReceive()` is called without an info struct.
- `ci/run.sh`: the CI, run locally (hosted CI is off); log in `ci/last-run.log`. Codelab: a Send/Reply deadlock step.

## 0.2.0 (2026-12-04)
- New check `blocking_chain`: priority inversion through any chain of `MsgSend` servers and mutex holders, rebuilt
  from the kernel trace alone (servers from `MsgReceive`, holders from `SyncMutexUnlock`, priorities from the trace).
- `rtdemo --via-server`: ctrl publishes through a "store" server thread, which hides the inversion from a
  mutex-only check.
- Real QNX 8.0 captures committed in `tests/real/` (plain TCG and `-icount`, plus the two runs shown in the demo
  video); the real-trace tests run by default, with a positive control.
- QEMU `-icount` support (`QGATE_ICOUNT`, `QGATE_SETTLE`, `qnx_serial.py --icount/--settle`) and
  `--platform qemu-icount`, which enforces wall-clock checks in virtual time. Spread measured with `scripts/spread.py`.
- `qgate` reads binary `.kev` traces directly (through the SDP's `traceprinter`) and `.gz`/`.xz` text, detected by
  content, with a 2 GiB decompressed-size cap.
- `scripts/check_publishable.sh` also blocks large files and secret-looking strings.

## 0.1.0 (2026-11-28)
- First captures on QNX 8.0 (QEMU x86_64, TCG): parser updated for the 8.0 `traceprinter` format (64-bit clocks,
  `USREVENT :EVENT:<n>`).
- Causal checks enforced everywhere; wall-clock checks `on = "hardware"`, reported only under emulation.
- Capture tooling (`scripts/capture.sh`, `scripts/qnx_serial.py`), one-file HTML report, codelab, demo video.

## 0.0.1 (2026-11-27)
- `traceprinter` text parser, metrics (wake-up latency, kernel-call duration, periodic loops, mutex inversion),
  TOML gate with baselines, JUnit output, synthetic test fixtures.

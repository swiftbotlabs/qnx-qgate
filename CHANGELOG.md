# Changelog

## Unreleased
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

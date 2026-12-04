# Changelog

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

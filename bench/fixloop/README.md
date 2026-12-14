# Model patch loop: every run

`scripts/fix_loop.py` (method in the [README](../../README.md#a-model-proposes-the-fix-the-gate-decides)). Each case: the
broken-only program must FAIL the gate first (control); the model's edits are applied, rebuilt with `qcc`, run 3 times
on QNX 8.0 under QEMU and gated; green = all 3 pass the gate and the program's own output check; red results go back to
the model, at most 3 patches. A failed or rate-limited API call is retried and never counted as a patch.

| file | model | green on the first patch | green within 3 |
|---|---|---|---|
| [`reference.json`](reference.json) | none: the known fix of each of the 10 cases (positive control) | 10 of 10 | 10 of 10 |
| [`gemini-3-flash-preview/trial1/`](gemini-3-flash-preview/trial1/results.json) | gemini-3-flash-preview | 6 of 7 | 7 of 7 |
| [`gemini-3.1-flash-lite/trial1/`](gemini-3.1-flash-lite/trial1/results.json) | gemini-3.1-flash-lite | 5 of 7 | 6 of 7 |
| [`gemini-3.1-flash-lite/trial2/`](gemini-3.1-flash-lite/trial2/results.json) | gemini-3.1-flash-lite | 5 of 7 | 6 of 7 |
| [`gemini-3.1-flash-lite/trial3/`](gemini-3.1-flash-lite/trial3/results.json) | gemini-3.1-flash-lite | 5 of 7 | 6 of 7 |
| [`gemini-3-flash-preview/heldout1/`](gemini-3-flash-preview/heldout1/results.json) | gemini-3-flash-preview, 3 held-out bugs | 3 of 3 | 3 of 3 |
| [`gemini-3.1-flash-lite/heldout1/`](gemini-3.1-flash-lite/heldout1/results.json) | gemini-3.1-flash-lite, 3 held-out bugs | 3 of 3 | 3 of 3 |

Each `results.json` holds, per case: the control verdict, and per patch the whole prompt, the model's answer, the
command line run, every run's gate verdict (failing checks with times removed), the program's output line (measured
times removed) and the result. `<case>-a<N>.c` is the patched source of patch N.

Hand review of the green patches (the gate decides green; this column says whether it is the known fix):

| case | known fix | gemini-3-flash-preview | gemini-3.1-flash-lite |
|---|---|---|---|
| rtdemo, direct | PTHREAD_PRIO_INHERIT | same | same |
| rtdemo, behind a server | PTHREAD_PRIO_INHERIT | same | same |
| Send/Reply ring | pulse back instead of a message | same | different: each node replies before forwarding (ring gone, nodes still forward) |
| AB-BA lock order | one lock order | same | same |
| message queue | writer at the reader's priority (60) | same, after 40 was rejected (tie with `devb-eide`) | 61 (runs 1, 2) or 50 (run 3), after 40 was rejected |
| interrupt handler | handler above the load | same (60) | same (40) |
| pulse backlog | less work per pulse than the period | same (and a priority raise) | never green: raised the priority each time, rejected each time |
| held out: lock held across `MsgSend()` | release the cache lock before sending | different: the store server replies before it takes the lock (ring gone) | same |
| held out: two servers sync by `MsgSend()` | B replies before it acknowledges | same | same |
| held out: three workers, three locks | one global lock order | same | same |

Not counted: a first run with gemini-3.5-flash used sources that still held a `no_pi` variable (the model restored the
switch) and then hit the API's daily quota; the sources were cleaned and every run above uses the clean ones.

Held-out bugs: `demo/svcmix.c` (cache, pingpong, workers) was written after every run above, with no fixed variant in
any C source; its fixes exist only in `scripts/fix_loop.py`'s REFERENCE table. The model sees the trace of the failing
control run, as CI would have it, and the gate uses the stock `examples/lockorder.toml` deadlock check, unchanged.

False rejections (a correct patch the gate failed): **0**. Every red patch was read by hand: gemini-3-flash-preview's
queue writer at 40 (ctrl still waits while `devb-eide` at 40 runs), gemini-3.1-flash-lite's queue writer at 40 (3 runs)
and its 5 pulse-consumer priority raises (the consumer still needs more time per pulse than the period).

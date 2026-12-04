| run | QEMU | gate exit | deadlock check: messages paired | hackbench waits on `pipe` | of them deferred replies | pmqtest wake-up p99, receiver #0 / #2 (µs) | programs' exit |
|---|---|---|---|---|---|---|---|
| pmqhb-01 | TCG | 0 | 17,086 | 16,122 | 8,980 | 34.67 / 111.36 | 0 |
| pmqhb-02 | TCG | 0 | 17,030 | 16,325 | 14,289 | 54.10 / 101.86 | 0 |
| pmqhb-03 | TCG | 0 | 17,599 | 16,871 | 14,767 | 28.17 / 103.78 | 0 |
| pmqhb-04 | TCG | 0 | 16,055 | 15,354 | 13,249 | 60.35 / 162.25 | 0 |
| pmqhb-05 | TCG | 0 | 17,605 | 16,889 | 14,810 | 40.51 / 95.11 | 0 |
| pmqhb-01 | -icount | 0 | 21,024 | 20,250 | 19,656 | 3.03 / 2.83 | 0 |
| pmqhb-02 | -icount | 0 | 21,046 | 20,250 | 19,668 | 3.03 / 3.03 | 0 |
| pmqhb-03 | -icount | 0 | 21,596 | 20,250 | 19,679 | 3.83 / 3.83 | 0 |
| pmqhb-04 | -icount | 2 | 479 | 0 | 0 | - / - | 0 |
| pmqhb-05 | -icount | 0 | 21,042 | 20,250 | 19,662 | 3.03 / 2.84 | 0 |

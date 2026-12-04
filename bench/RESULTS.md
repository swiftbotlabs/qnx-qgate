| bug planted | gate check(s) | broken builds caught | fixed builds flagged | platform |
|---|---|---|---|---|
| Send/Reply ring (K = 2..6 processes) | `no Send/Reply deadlock` | **10/10** | **0/10** | qemu |
| interrupt handler below a CPU load | `handler missed interrupts` | **10/10** | **0/10** | qemu |
| pulse consumer slower than producer | `consumer keeps up with its pulses` | **10/10** | **0/10** | qemu |
| rt-tests pi_stress, mutex without priority inheritance | `high priority inversion`, `high blocking chain inversion` | **10/10** | **0/10** | qemu |
| rt-tests cyclictest priority below a CPU load | `timer interrupt -> cyclictest thread, max` | **10/10** | **0/10** | qemu-icount |
| rtdemo --no-pi, direct and behind a server | `ctrl priority inversion`, `ctrl blocking chain inversion` | **10/10** | **0/10** | qemu |
| two mutexes taken in opposite orders (AB-BA) | `no deadlock (mutexes or Send/Reply)` | **10/10** | **0/10** | qemu |

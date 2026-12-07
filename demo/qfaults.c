/*
 * qfaults: small QNX 8.0 programs with one planted real-time fault each, and the fixed version of each.
 * They exist to prove qgate's causal checks: every check must fire on the broken variant and stay quiet on the
 * fixed one, on real kernel traces.
 *
 *   qfaults deadlock --nodes K [--trip-ms T] [--fixed] [--seconds S]
 *       K processes, one server thread each, chained by MsgSend(): node 0 gets a 1 ms timer pulse and sends a
 *       request to node 1, node i forwards it to node i+1 before replying. After T ms node 0 marks one request as an
 *       "audit". BROKEN: the last node reports the audit back to node 0 with MsgSend() while node 0 is still
 *       REPLY-blocked on node 1, which closes a Send/Reply cycle (K = 2 is "A sends to B while B sends to A"): every
 *       node blocks forever. FIXED: the last node reports with MsgSendPulse(), which never blocks (the usual QNX rule:
 *       messages go one way, notifications come back as pulses).
 *
 *   qfaults irq --handler-prio P [--irq-period-us I --hog-prio H --hog-burst-us B --hog-period-us X] [--seconds S]
 *       A thread attached to a periodic device interrupt (QEMU's HPET, every I us; InterruptAttachThread +
 *       InterruptWait) handles each interrupt, while an unrelated SCHED_FIFO thread burns B us of CPU every X us at priority H.
 *       BROKEN: P < H, so the handler waits behind the burst and interrupts fire again before it ran.
 *       FIXED: P > H.
 *
 *   qfaults load --prio H --burst-us B --period-us X [--seconds S]
 *       Background CPU load only: one SCHED_FIFO thread at priority H burning B us every X us (used next to
 *       third-party programs such as cyclictest).
 *
 *   qfaults lockorder [--trip-ms T] [--fixed] [--seconds S]
 *       Two threads of one process share two mutexes, `cfg` and `log`. The writer (prio 20) loops: lock cfg, work
 *       100 us, lock log, work 10 us, unlock both. The flusher (prio 21) wakes every 1 ms and takes both too.
 *       BROKEN: after T ms the flusher takes them in the other order (log, then cfg; a rarely used path): when it
 *       wakes while the writer holds cfg, each thread waits for the mutex the other holds, forever (AB-BA).
 *       FIXED: the flusher always takes cfg first. Prints how many times each thread got through.
 *
 *   qfaults pulse --period-us P --work-us W [--seconds S]
 *       A producer thread (prio 30) sends a pulse every P us to a consumer thread (prio 20) that needs W us per
 *       pulse. BROKEN: W > P, pulses queue up in the kernel faster than they are received. FIXED: W < P.
 *
 * All threads are pinned to CPU 0 and use SCHED_FIFO, so priorities decide who runs.
 * Build: qcc -Vgcc_ntox86_64 -O2 -Wall -o qfaults qfaults.c
 */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/neutrino.h>
#include <sys/mman.h>
#include <sys/wait.h>
#include <mqueue.h>
#include <fcntl.h>

#define MAX_NODES 8
#define PULSE_TICK (_PULSE_CODE_MINAVAIL + 1)
#define PULSE_AUDIT (_PULSE_CODE_MINAVAIL + 2)
#define PULSE_WORK (_PULSE_CODE_MINAVAIL + 3)

static int seconds = 2;

static uint64_t now_ns(void) {
    struct timespec ts;
    clock_gettime(CLOCK_MONOTONIC, &ts);
    return (uint64_t)ts.tv_sec * 1000000000ull + ts.tv_nsec;
}

static void spin_us(unsigned us) {
    uint64_t end = now_ns() + (uint64_t)us * 1000u;
    while (now_ns() < end) { }
}

static void pin_and_prio(int prio) {
    if (ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)1u) == -1) perror("runmask");
    struct sched_param sp = { .sched_priority = prio };
    int rc = pthread_setschedparam(pthread_self(), SCHED_FIFO, &sp);
    if (rc) fprintf(stderr, "setschedparam(%d): %s\n", prio, strerror(rc));
}

static void ts_add_ns(struct timespec *t, long ns) {
    t->tv_nsec += ns;
    while (t->tv_nsec >= 1000000000L) { t->tv_nsec -= 1000000000L; t->tv_sec++; }
}

static long arg_long(int argc, char **argv, const char *name, long def, long lo, long hi) {
    for (int i = 1; i + 1 < argc; i++) {
        if (strcmp(argv[i], name) == 0) {
            char *end;
            long v = strtol(argv[i + 1], &end, 10);
            if (*end || v < lo || v > hi) {
                fprintf(stderr, "qfaults: %s must be %ld..%ld\n", name, lo, hi);
                exit(2);
            }
            return v;
        }
    }
    return def;
}

static int has_flag(int argc, char **argv, const char *name) {
    for (int i = 1; i < argc; i++) if (strcmp(argv[i], name) == 0) return 1;
    return 0;
}

/* ------------------------------------------------------------------------------------------- deadlock */

struct req { uint16_t type; uint16_t subtype; int32_t hops; int32_t audit; };
struct chan { pid_t pid; int chid; };

static int node_main(int idx, int nodes, int trip_ms, int fixed, int in_fd, int out_fd) {
    pin_and_prio(20);
    int chid = ChannelCreate(0);
    if (chid == -1) { perror("ChannelCreate"); return 1; }
    struct chan me = { getpid(), chid }, all[MAX_NODES];
    if (write(out_fd, &me, sizeof me) != sizeof me) return 1;
    if (read(in_fd, all, sizeof(struct chan) * nodes) != (ssize_t)(sizeof(struct chan) * nodes)) return 1;
    int next = ConnectAttach(0, all[(idx + 1) % nodes].pid, all[(idx + 1) % nodes].chid, _NTO_SIDE_CHANNEL, 0);
    int first = ConnectAttach(0, all[0].pid, all[0].chid, _NTO_SIDE_CHANNEL, 0);
    if (next == -1 || first == -1) { perror("ConnectAttach"); return 1; }
    long ticks = 0, sent = 0;
    if (idx == 0) {
        struct sigevent ev;
        SIGEV_PULSE_INIT(&ev, ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0), 20, PULSE_TICK, 0);
        timer_t t;
        if (timer_create(CLOCK_MONOTONIC, &ev, &t) == -1) { perror("timer_create"); return 1; }
        struct itimerspec its = { { 0, 1000000 }, { 0, 1000000 } };
        timer_settime(t, 0, &its, NULL);
    }
    for (;;) {
        union { struct _pulse p; struct req r; } m;
        int rcvid = MsgReceive(chid, &m, sizeof m, NULL);
        if (rcvid == -1) { perror("MsgReceive"); return 1; }
        if (rcvid == 0) {
            if (idx == 0 && m.p.code == PULSE_TICK) {
                ticks++;
                struct req r = { 0x100, 0, 0, ticks == trip_ms };
                if (MsgSend(next, &r, sizeof r, NULL, 0) == -1) { perror("MsgSend"); return 1; }
                sent++;
            }
            continue;
        }
        if (idx == 0) {            /* only reached in the broken variant: the audit report comes back as a message */
            MsgReply(rcvid, 0, NULL, 0);
            continue;
        }
        spin_us(20);
        m.r.hops++;
        if (idx < nodes - 1) {
            MsgSend(next, &m.r, sizeof m.r, NULL, 0);
        } else if (m.r.audit) {
            if (fixed) MsgSendPulse(first, 20, PULSE_AUDIT, m.r.hops);
            else MsgSend(first, &m.r, sizeof m.r, NULL, 0);   /* closes the cycle: node 0 waits for our reply */
        }
        MsgReply(rcvid, 0, NULL, 0);
    }
}

static int run_deadlock(int argc, char **argv) {
    int nodes = (int)arg_long(argc, argv, "--nodes", 2, 2, MAX_NODES);
    int trip = (int)arg_long(argc, argv, "--trip-ms", 100, 1, 100000);
    int fixed = has_flag(argc, argv, "--fixed");
    int up[MAX_NODES][2], down[MAX_NODES][2];
    pid_t pids[MAX_NODES];
    struct chan all[MAX_NODES];
    for (int i = 0; i < nodes; i++) {
        if (pipe(up[i]) || pipe(down[i])) { perror("pipe"); return 1; }
        pids[i] = fork();
        if (pids[i] == -1) { perror("fork"); return 1; }
        if (pids[i] == 0) _exit(node_main(i, nodes, trip, fixed, down[i][0], up[i][1]));
    }
    for (int i = 0; i < nodes; i++)
        if (read(up[i][0], &all[i], sizeof all[i]) != sizeof all[i]) { fprintf(stderr, "node %d setup\n", i); return 1; }
    for (int i = 0; i < nodes; i++)
        if (write(down[i][1], all, sizeof(struct chan) * nodes) < 0) return 1;
    sleep(seconds);
    int alive = 0;
    for (int i = 0; i < nodes; i++) if (waitpid(pids[i], NULL, WNOHANG) == 0) alive++;
    for (int i = 0; i < nodes; i++) kill(pids[i], SIGKILL);
    for (int i = 0; i < nodes; i++) waitpid(pids[i], NULL, 0);
    printf("qfaults: deadlock nodes=%d trip_ms=%d variant=%s nodes_alive_at_end=%d\n",
           nodes, trip, fixed ? "fixed" : "broken", alive);
    return 0;
}

/* ------------------------------------------------------------------------------------------ lockorder */

static pthread_mutex_t m_cfg = PTHREAD_MUTEX_INITIALIZER, m_log = PTHREAD_MUTEX_INITIALIZER;
static volatile unsigned long writer_rounds = 0, flusher_rounds = 0;
static int lo_trip_ms = 100, lo_fixed = 0;

static void *lo_writer(void *arg) {
    (void)arg;
    pin_and_prio(20);
    for (;;) {
        pthread_mutex_lock(&m_cfg);
        spin_us(100);
        pthread_mutex_lock(&m_log);
        spin_us(10);
        pthread_mutex_unlock(&m_log);
        pthread_mutex_unlock(&m_cfg);
        writer_rounds++;
    }
    return NULL;
}

static void *lo_flusher(void *arg) {
    (void)arg;
    pin_and_prio(21);
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    for (long tick = 1;; tick++) {
        ts_add_ns(&next, 1000000);
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        pthread_mutex_t *first = &m_cfg, *second = &m_log;
        if (!lo_fixed && tick >= lo_trip_ms) { first = &m_log; second = &m_cfg; }   /* the bug: reversed order */
        pthread_mutex_lock(first);
        spin_us(5);
        pthread_mutex_lock(second);
        spin_us(5);
        pthread_mutex_unlock(second);
        pthread_mutex_unlock(first);
        flusher_rounds++;
    }
    return NULL;
}

static int run_lockorder(int argc, char **argv) {
    lo_trip_ms = (int)arg_long(argc, argv, "--trip-ms", 100, 1, 100000);
    lo_fixed = has_flag(argc, argv, "--fixed");
    pin_and_prio(30);
    pthread_t w, f;
    if (pthread_create(&w, NULL, lo_writer, NULL) || pthread_create(&f, NULL, lo_flusher, NULL)) {
        perror("pthread_create");
        return 1;
    }
    unsigned long w0 = 0, f0 = 0;
    for (int i = 0; i < seconds * 10; i++) {   /* sample progress every 100 ms */
        w0 = writer_rounds; f0 = flusher_rounds;
        usleep(100000);
    }
    int stuck = writer_rounds == w0 && flusher_rounds == f0;
    printf("qfaults: lockorder trip_ms=%d variant=%s writer_rounds=%lu flusher_rounds=%lu stuck=%d\n",
           lo_trip_ms, lo_fixed ? "fixed" : "broken", writer_rounds, flusher_rounds, stuck);
    return 0;   /* exiting ends the process and its threads, deadlocked or not */
}

/* ------------------------------------------------------------------------------------------------ irq */

static volatile int irq_running = 1;
static int handler_prio = 60, hog_prio = 30, hog_burst = 3000, hog_period = 5000;
static unsigned long irqs = 0;

/* The interrupt source is QEMU's HPET (x86 PC machine), which QNX 8.0 does not use: we program timer 0 to fire
 * every --irq-period-us, routed to I/O APIC pin 2, and attach a handler thread to it, as a device driver would.
 * (The system clock interrupt is the kernel's own and cannot be attached to: EBUSY.) */
#define HPET_BASE 0xFED00000u
#define HPET_INTR 2
static volatile uint64_t *hpet;
static int irq_period_us = 1000;

static int hpet_start(void) {
    hpet = mmap_device_memory(NULL, 0x400, PROT_READ | PROT_WRITE | PROT_NOCACHE, 0, HPET_BASE);
    if (hpet == MAP_FAILED) { perror("mmap_device_memory(HPET)"); return -1; }
    uint64_t fs = hpet[0] >> 32;                     /* counter period in femtoseconds */
    if (fs == 0 || fs > 100000000ull) { fprintf(stderr, "qfaults: no HPET\n"); return -1; }
    uint64_t ticks = (uint64_t)irq_period_us * 1000000000ull / fs;
    hpet[0x10 / 8] = 0;                              /* stop */
    hpet[0x100 / 8] = (1ull << 2) | (1ull << 3) | (1ull << 6) | ((uint64_t)HPET_INTR << 9);  /* enable, periodic */
    hpet[0x108 / 8] = hpet[0xf0 / 8] + ticks;
    hpet[0x108 / 8] = ticks;
    hpet[0x10 / 8] = 1;                              /* go */
    return 0;
}

static void *irq_handler(void *arg) {
    (void)arg;
    pin_and_prio(handler_prio);
    if (ThreadCtl(_NTO_TCTL_IO, 0) == -1) { perror("ThreadCtl(IO)"); return NULL; }
    int id = InterruptAttachThread(HPET_INTR, 0);
    if (id == -1) { perror("InterruptAttachThread"); return NULL; }
    if (hpet_start() == -1) return NULL;
    while (irq_running) {
        if (InterruptWait(_NTO_INTR_WAIT_FLAGS_UNMASK, NULL) == -1) { perror("InterruptWait"); break; }
        irqs++;
        spin_us(10);                    /* the handler's own work */
    }
    return NULL;
}

static void *hog(void *arg) {
    (void)arg;
    pin_and_prio(hog_prio);
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    while (irq_running) {
        spin_us((unsigned)hog_burst);
        ts_add_ns(&next, (long)hog_period * 1000L);
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
    }
    return NULL;
}

static int run_irq(int argc, char **argv) {
    handler_prio = (int)arg_long(argc, argv, "--handler-prio", 60, 1, 250);
    hog_prio = (int)arg_long(argc, argv, "--hog-prio", 30, 1, 250);
    hog_burst = (int)arg_long(argc, argv, "--hog-burst-us", 3000, 0, 100000);
    hog_period = (int)arg_long(argc, argv, "--hog-period-us", 5000, 100, 1000000);
    irq_period_us = (int)arg_long(argc, argv, "--irq-period-us", 1000, 100, 1000000);
    if (hog_burst >= hog_period) { fprintf(stderr, "qfaults: burst must be < period\n"); return 2; }
    pin_and_prio(100);
    pthread_t h, g;
    pthread_create(&h, NULL, irq_handler, NULL);   /* tid 2 */
    pthread_create(&g, NULL, hog, NULL);           /* tid 3 */
    sleep(seconds);
    irq_running = 0;
    pthread_join(g, NULL);
    if (hpet && hpet != MAP_FAILED) hpet[0x10 / 8] = 0;
    printf("qfaults: irq irq_period_us=%d handler_prio=%d hog_prio=%d burst_us=%d period_us=%d interrupts_handled=%lu\n",
           irq_period_us, handler_prio, hog_prio, hog_burst, hog_period, irqs);
    fflush(stdout);
    _exit(0);                                      /* the handler may still sit in InterruptWait */
}

static int run_load(int argc, char **argv) {
    hog_prio = (int)arg_long(argc, argv, "--prio", 30, 1, 250);
    hog_burst = (int)arg_long(argc, argv, "--burst-us", 3000, 0, 100000);
    hog_period = (int)arg_long(argc, argv, "--period-us", 5000, 100, 1000000);
    if (hog_burst >= hog_period) { fprintf(stderr, "qfaults: burst must be < period\n"); return 2; }
    pin_and_prio(100);
    pthread_t g;
    pthread_create(&g, NULL, hog, NULL);           /* tid 2 */
    sleep(seconds);
    irq_running = 0;
    pthread_join(g, NULL);
    printf("qfaults: load prio=%d burst_us=%d period_us=%d\n", hog_prio, hog_burst, hog_period);
    return 0;
}

/* ---------------------------------------------------------------------------------------------- pulse */

static int pulse_chid = -1, period_us = 1000, work_us = 500;
static volatile int pulse_running = 1;
static unsigned long pulses_sent = 0, pulses_failed = 0, pulses_handled = 0;

static void *consumer(void *arg) {
    (void)arg;
    pin_and_prio(20);
    struct _pulse p;
    while (pulse_running) {
        if (MsgReceivePulse(pulse_chid, &p, sizeof p, NULL) == -1) break;
        if (p.code == PULSE_WORK) { spin_us((unsigned)work_us); pulses_handled++; }
    }
    return NULL;
}

static void *producer(void *arg) {
    (void)arg;
    pin_and_prio(30);
    int coid = ConnectAttach(0, 0, pulse_chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) { perror("ConnectAttach"); return NULL; }
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    while (pulse_running) {
        ts_add_ns(&next, (long)period_us * 1000L);
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        if (MsgSendPulse(coid, 20, PULSE_WORK, 0) == -1) pulses_failed++;
        else pulses_sent++;
    }
    return NULL;
}

static int run_pulse(int argc, char **argv) {
    period_us = (int)arg_long(argc, argv, "--period-us", 1000, 50, 1000000);
    work_us = (int)arg_long(argc, argv, "--work-us", 500, 0, 1000000);
    pin_and_prio(100);
    pulse_chid = ChannelCreate(0);
    if (pulse_chid == -1) { perror("ChannelCreate"); return 1; }
    pthread_t c, p;
    pthread_create(&c, NULL, consumer, NULL);      /* tid 2 */
    pthread_create(&p, NULL, producer, NULL);      /* tid 3 */
    sleep(seconds);
    pulse_running = 0;
    pthread_join(p, NULL);
    printf("qfaults: pulse period_us=%d work_us=%d sent=%lu failed=%lu handled=%lu\n",
           period_us, work_us, pulses_sent, pulses_failed, pulses_handled);
    fflush(stdout);
    _exit(0);
}

/* -------------------------------------------------------------------------------------------- mqueue */

/* A priority inversion through a POSIX message queue. ctrl (the main thread, tid 1, priority 60) waits in
 * mq_receive() for readings that sensor (tid 2) sends every --period-us; hog (tid 3, priority 30) burns
 * --burst-us every 5 ms. broken: sensor runs at priority 10, so hog keeps it off the CPU while ctrl waits (a queue
 * carries no priority inheritance); fixed: sensor runs at ctrl's priority 60. One CPU. */
static int mq_period_us = 1000, mq_sensor_prio = 10;
static volatile int mq_running = 1;
static unsigned long mq_sent = 0, mq_got = 0;
static uint64_t mq_worst_gap_ns = 0;
static mqd_t mq_q = (mqd_t)-1;

static void *mq_sensor(void *arg) {
    (void)arg;
    pin_and_prio(mq_sensor_prio);
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    while (mq_running) {
        ts_add_ns(&next, (long)mq_period_us * 1000L);
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        spin_us(50);                                  /* read the sensor */
        uint64_t v = now_ns();
        if (mq_send(mq_q, (const char *)&v, sizeof v, 1) == 0) mq_sent++;
    }
    return NULL;
}

static int run_mqueue(int argc, char **argv) {
    mq_period_us = (int)arg_long(argc, argv, "--period-us", 1000, 100, 1000000);
    hog_prio = 30;
    hog_burst = (int)arg_long(argc, argv, "--burst-us", 3000, 0, 4900);
    hog_period = 5000;
    mq_sensor_prio = has_flag(argc, argv, "--fixed") ? 60 : 10;
    pin_and_prio(60);
    struct mq_attr at = { .mq_maxmsg = 8, .mq_msgsize = sizeof(uint64_t) };
    mq_unlink("/qfaults-mq");
    mq_q = mq_open("/qfaults-mq", O_CREAT | O_RDWR, 0600, &at);
    if (mq_q == (mqd_t)-1) { perror("mq_open"); return 1; }
    pthread_t s, g;
    if (pthread_create(&s, NULL, mq_sensor, NULL) || pthread_create(&g, NULL, hog, NULL)) {   /* tid 2, tid 3 */
        perror("pthread_create");
        return 1;
    }
    uint64_t end = now_ns() + (uint64_t)seconds * 1000000000ull, last = 0;
    while (now_ns() < end) {
        uint64_t v;
        struct timespec dl;
        clock_gettime(CLOCK_REALTIME, &dl);
        ts_add_ns(&dl, 100000000L);
        if (mq_timedreceive(mq_q, (char *)&v, sizeof v, NULL, &dl) == (ssize_t)sizeof v) {
            uint64_t t = now_ns();
            if (last && t - last > mq_worst_gap_ns) mq_worst_gap_ns = t - last;
            last = t;
            mq_got++;
        }
    }
    mq_running = 0;
    irq_running = 0;
    pthread_join(s, NULL);
    pthread_join(g, NULL);
    mq_close(mq_q);
    mq_unlink("/qfaults-mq");
    printf("qfaults: mqueue variant=%s sensor_prio=%d period_us=%d burst_us=%d sent=%lu received=%lu worst_gap_us=%llu\n",
           mq_sensor_prio == 60 ? "fixed" : "broken", mq_sensor_prio, mq_period_us, hog_burst, mq_sent, mq_got,
           (unsigned long long)(mq_worst_gap_ns / 1000));
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) {
        fprintf(stderr, "usage: qfaults deadlock|irq|load|lockorder|mqueue|pulse [options]\n");
        return 2;
    }
    seconds = (int)arg_long(argc, argv, "--seconds", 2, 1, 3600);
    if (strcmp(argv[1], "deadlock") == 0) return run_deadlock(argc, argv);
    if (strcmp(argv[1], "irq") == 0) return run_irq(argc, argv);
    if (strcmp(argv[1], "pulse") == 0) return run_pulse(argc, argv);
    if (strcmp(argv[1], "load") == 0) return run_load(argc, argv);
    if (strcmp(argv[1], "lockorder") == 0) return run_lockorder(argc, argv);
    if (strcmp(argv[1], "mqueue") == 0) return run_mqueue(argc, argv);
    fprintf(stderr, "qfaults: unknown mode %s\n", argv[1]);
    return 2;
}

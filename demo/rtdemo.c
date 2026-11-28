/*
 * rtdemo: a small QNX 8.0 real-time workload for qgate.
 *
 *   ctrl   prio 50  1 kHz periodic control loop (clock_nanosleep, absolute), takes the shared mutex every cycle
 *   logger prio 10  every 10 ms holds the shared mutex for ~300 us while "flushing"
 *   telem  prio 30  unrelated busy work (~700 us) triggered while the logger holds the mutex
 *   client prio 20  every 5 ms MsgSend() to the in-process server thread (prio 25) and waits for the reply
 *
 * All threads are pinned to CPU 0 so priorities decide who runs.
 * With --no-pi the shared mutex is created with PTHREAD_PRIO_NONE: the logger is not boosted while ctrl waits,
 * telem preempts it, and ctrl misses its deadline (unbounded priority inversion). Default: PTHREAD_PRIO_INHERIT.
 *
 * User trace events (for qgate `periodic` checks): id 1 = cycle released, id 2 = cycle done.
 *
 * Build: qcc -Vgcc_ntox86_64 -O2 -Wall -o rtdemo rtdemo.c
 * Run:   rtdemo [--no-pi] [--seconds N] [--msg-work-us N]
 */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <semaphore.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/neutrino.h>
#include <sys/trace.h>

#define EV_TICK 1
#define EV_DONE 2

static pthread_mutex_t shared;
static sem_t telem_go;
static volatile int running = 1;
static int chid = -1;
static int msg_work_us = 20;
static unsigned long misses = 0, cycles = 0;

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

static void *ctrl(void *arg) {
    (void)arg;
    pin_and_prio(50);
    struct timespec next;
    clock_gettime(CLOCK_MONOTONIC, &next);
    while (running) {
        ts_add_ns(&next, 1000000L);
        clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, &next, NULL);
        uint64_t rel = now_ns();
        TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, _NTO_TRACE_USERFIRST + EV_TICK, (int)cycles, 0);
        spin_us(100);                       /* read sensors, compute */
        pthread_mutex_lock(&shared);        /* publish state */
        spin_us(20);
        pthread_mutex_unlock(&shared);
        TraceEvent(_NTO_TRACE_INSERTSUSEREVENT, _NTO_TRACE_USERFIRST + EV_DONE, (int)cycles, 0);
        if (now_ns() - rel > 500000ull) misses++;
        cycles++;
    }
    return NULL;
}

static void *logger(void *arg) {
    (void)arg;
    pin_and_prio(10);
    while (running) {
        usleep(10000);
        pthread_mutex_lock(&shared);
        sem_post(&telem_go);                /* an unrelated event lands while we hold the lock */
        spin_us(300);                       /* flush log buffer */
        pthread_mutex_unlock(&shared);
    }
    return NULL;
}

static void *telem(void *arg) {
    (void)arg;
    pin_and_prio(30);
    while (running) {
        if (sem_wait(&telem_go) == -1) continue;
        spin_us(700);                       /* compress + package telemetry */
    }
    return NULL;
}

static void *server(void *arg) {
    (void)arg;
    pin_and_prio(25);
    char buf[64];
    while (running) {
        struct _msg_info info;
        int rcvid = MsgReceive(chid, buf, sizeof buf, &info);
        if (rcvid <= 0) continue;
        spin_us((unsigned)msg_work_us);
        MsgReply(rcvid, EOK, buf, 16);
    }
    return NULL;
}

static void *client(void *arg) {
    (void)arg;
    pin_and_prio(20);
    int coid = ConnectAttach(0, 0, chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) { perror("ConnectAttach"); return NULL; }
    char req[16] = "status?", rep[16];
    while (running) {
        usleep(5000);
        if (MsgSend(coid, req, sizeof req, rep, sizeof rep) == -1) perror("MsgSend");
    }
    ConnectDetach(coid);
    return NULL;
}

int main(int argc, char **argv) {
    int no_pi = 0, seconds = 3;
    for (int i = 1; i < argc; i++) {
        if (!strcmp(argv[i], "--no-pi")) no_pi = 1;
        else if (!strcmp(argv[i], "--seconds") && i + 1 < argc) seconds = atoi(argv[++i]);
        else if (!strcmp(argv[i], "--msg-work-us") && i + 1 < argc) msg_work_us = atoi(argv[++i]);
        else { fprintf(stderr, "usage: %s [--no-pi] [--seconds N] [--msg-work-us N]\n", argv[0]); return 2; }
    }
    pthread_mutexattr_t ma;
    pthread_mutexattr_init(&ma);
    pthread_mutexattr_setprotocol(&ma, no_pi ? PTHREAD_PRIO_NONE : PTHREAD_PRIO_INHERIT);
    pthread_mutex_init(&shared, &ma);
    sem_init(&telem_go, 0, 0);
    chid = ChannelCreate(0);
    if (chid == -1) { perror("ChannelCreate"); return 1; }

    /* Thread creation order fixes tids: ctrl=2 logger=3 telem=4 server=5 client=6 (main=1). */
    void *(*fn[])(void *) = { ctrl, logger, telem, server, client };
    pthread_t th[5];
    for (int i = 0; i < 5; i++) pthread_create(&th[i], NULL, fn[i], NULL);
    sleep((unsigned)seconds);
    running = 0;
    sleep(1);
    printf("rtdemo: mutex=%s cycles=%lu deadline_misses(>500us)=%lu\n",
           no_pi ? "PRIO_NONE" : "PRIO_INHERIT", cycles, misses);
    return 0;
}

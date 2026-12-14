/*
 * svcmix: three small QNX 8.0 programs written after the fix loop's first benchmark, each with one concurrency bug,
 * for scripts/fix_loop.py's held-out cases. There is no fixed variant in this file: the fixes are in fix_loop.py's
 * REFERENCE table only.
 *
 *   svcmix cache    [--seconds S]   a lookup thread asks a store server for misses over MsgSend()
 *   svcmix pingpong [--seconds S]   two server threads that sync with each other over MsgSend()
 *   svcmix workers  [--seconds S]   three workers that each update two of three shared tables
 *
 * Each prints one line with its work counters and exits 0 after S seconds (default 1), stuck or not.
 * Build: qcc -Vgcc_ntox86_64 -O2 -Wall -o svcmix svcmix.c
 */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>
#include <sys/neutrino.h>

static int seconds = 1;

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

static void sleep_ms(long ms) {
    struct timespec t = { ms / 1000, (ms % 1000) * 1000000L };
    nanosleep(&t, NULL);
}

static int start(pthread_t *t, void *(*fn)(void *), void *arg) {
    int rc = pthread_create(t, NULL, fn, arg);
    if (rc) fprintf(stderr, "pthread_create: %s\n", strerror(rc));
    return rc;
}

/* ------------------------------------------------------------------------------------------------ cache */

struct fetch { uint16_t type; uint16_t key; };

static pthread_mutex_t cache_lock = PTHREAD_MUTEX_INITIALIZER;
static int cache[64];
static int store_chid = -1;
static volatile unsigned long lookups = 0, fetches = 0, store_served = 0, store_misses_logged = 0;

static void *store_server(void *arg) {
    (void)arg;
    pin_and_prio(22);
    struct fetch f;
    for (;;) {
        int rcvid = MsgReceive(store_chid, &f, sizeof f, NULL);
        if (rcvid <= 0) continue;
        int value = (f.key * 7919) % 1000;
        spin_us(30);
        pthread_mutex_lock(&cache_lock);
        store_misses_logged++;
        pthread_mutex_unlock(&cache_lock);
        store_served++;
        MsgReply(rcvid, EOK, &value, sizeof value);
    }
    return NULL;
}

static void *lookup_thread(void *arg) {
    (void)arg;
    pin_and_prio(20);
    int coid = ConnectAttach(0, 0, store_chid, _NTO_SIDE_CHANNEL, 0);
    if (coid == -1) { perror("ConnectAttach"); return NULL; }
    for (unsigned key = 0;; key = (key + 1) % 200) {
        pthread_mutex_lock(&cache_lock);
        int slot = key % 64;
        if (cache[slot] == 0 || key >= 64) {
            struct fetch f = { 1, (uint16_t)key };
            int value = 0;
            if (MsgSend(coid, &f, sizeof f, &value, sizeof value) == 0) cache[slot] = value + 1;
            fetches++;
        }
        lookups++;
        pthread_mutex_unlock(&cache_lock);
        spin_us(50);
        if (lookups % 20 == 0) sleep_ms(1);
    }
    return NULL;
}

static int run_cache(void) {
    pin_and_prio(30);
    store_chid = ChannelCreate(0);
    if (store_chid == -1) { perror("ChannelCreate"); return 1; }
    pthread_t s, l;
    if (start(&s, store_server, NULL) || start(&l, lookup_thread, NULL)) return 1;
    sleep_ms(seconds * 1000L);
    printf("svcmix: cache lookups=%lu fetches=%lu served=%lu\n", lookups, fetches, store_served);
    return 0;
}

/* --------------------------------------------------------------------------------------------- pingpong */

struct sync_msg { uint16_t type; uint16_t round; };

static int chid_a = -1, chid_b = -1;
static volatile unsigned long syncs = 0, acks = 0, a_ticks = 0;

static void *ticker(void *arg) {
    (void)arg;
    pin_and_prio(25);
    int to_a = ConnectAttach(0, 0, chid_a, _NTO_SIDE_CHANNEL, 0);
    if (to_a == -1) { perror("ConnectAttach"); return NULL; }
    for (;;) {
        sleep_ms(2);
        MsgSendPulse(to_a, 21, _PULSE_CODE_MINAVAIL + 1, 0);
    }
    return NULL;
}

static void *server_a(void *arg) {
    (void)arg;
    pin_and_prio(21);
    int to_b = ConnectAttach(0, 0, chid_b, _NTO_SIDE_CHANNEL, 0);
    if (to_b == -1) { perror("ConnectAttach"); return NULL; }
    union { struct _pulse pulse; struct sync_msg m; } in;
    struct sync_msg out = { 1, 0 };
    for (;;) {
        int rcvid = MsgReceive(chid_a, &in, sizeof in, NULL);
        if (rcvid == 0) {
            a_ticks++;
            if (a_ticks % 10 == 0) {
                out.round++;
                if (MsgSend(to_b, &out, sizeof out, NULL, 0) == 0) syncs++;
            }
        } else if (rcvid > 0) {
            acks++;
            MsgReply(rcvid, EOK, NULL, 0);
        }
    }
    return NULL;
}

static void *server_b(void *arg) {
    (void)arg;
    pin_and_prio(20);
    int to_a = ConnectAttach(0, 0, chid_a, _NTO_SIDE_CHANNEL, 0);
    if (to_a == -1) { perror("ConnectAttach"); return NULL; }
    struct sync_msg m;
    for (;;) {
        int rcvid = MsgReceive(chid_b, &m, sizeof m, NULL);
        if (rcvid <= 0) continue;
        spin_us(40);
        struct sync_msg ack = { 2, m.round };
        MsgSend(to_a, &ack, sizeof ack, NULL, 0);
        MsgReply(rcvid, EOK, NULL, 0);
    }
    return NULL;
}

static int run_pingpong(void) {
    pin_and_prio(30);
    chid_a = ChannelCreate(0);
    chid_b = ChannelCreate(0);
    if (chid_a == -1 || chid_b == -1) { perror("ChannelCreate"); return 1; }
    pthread_t a, b, t;
    if (start(&b, server_b, NULL) || start(&a, server_a, NULL) || start(&t, ticker, NULL)) return 1;
    sleep_ms(seconds * 1000L);
    printf("svcmix: pingpong syncs=%lu acks=%lu ticks=%lu\n", syncs, acks, a_ticks);
    return 0;
}

/* ---------------------------------------------------------------------------------------------- workers */

static pthread_mutex_t table[3] = { PTHREAD_MUTEX_INITIALIZER, PTHREAD_MUTEX_INITIALIZER, PTHREAD_MUTEX_INITIALIZER };
static long cells[3];
static volatile unsigned long done[3];

struct job { int id; int src; int dst; };

static void *worker(void *arg) {
    struct job *j = arg;
    pin_and_prio(20);
    for (;;) {
        pthread_mutex_lock(&table[j->src]);
        long v = cells[j->src];
        sleep_ms(1);
        pthread_mutex_lock(&table[j->dst]);
        cells[j->dst] += v % 3 + 1;
        pthread_mutex_unlock(&table[j->dst]);
        pthread_mutex_unlock(&table[j->src]);
        done[j->id]++;
        spin_us(100);
    }
    return NULL;
}

static int run_workers(void) {
    pin_and_prio(30);
    static struct job jobs[3] = { { 0, 0, 1 }, { 1, 1, 2 }, { 2, 2, 0 } };
    pthread_t t[3];
    for (int i = 0; i < 3; i++) if (start(&t[i], worker, &jobs[i])) return 1;
    sleep_ms(seconds * 1000L);
    printf("svcmix: workers done0=%lu done1=%lu done2=%lu\n", done[0], done[1], done[2]);
    return 0;
}

int main(int argc, char **argv) {
    if (argc < 2) { fprintf(stderr, "usage: svcmix cache|pingpong|workers [--seconds S]\n"); return 2; }
    for (int i = 2; i + 1 < argc; i++) if (!strcmp(argv[i], "--seconds")) seconds = atoi(argv[i + 1]);
    if (seconds < 1 || seconds > 30) { fprintf(stderr, "svcmix: --seconds 1..30\n"); return 2; }
    setvbuf(stdout, NULL, _IOLBF, 0);
    if (!strcmp(argv[1], "cache")) return run_cache();
    if (!strcmp(argv[1], "pingpong")) return run_pingpong();
    if (!strcmp(argv[1], "workers")) return run_workers();
    fprintf(stderr, "svcmix: unknown program %s\n", argv[1]);
    return 2;
}

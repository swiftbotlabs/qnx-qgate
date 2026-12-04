/* qgate: single-node libnuma shim for rt-tests on QNX 8.0 (Apache-2.0, part of qgate). */
#include <errno.h>
#include <stdint.h>
#include <stdlib.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>
#include "include/numa.h"

static unsigned ncpu(void) { return _syspage_ptr->num_cpu; }
int numa_available(void) { return -1; }          /* tells rt-tests: no NUMA, use plain malloc and SMP paths */
int numa_node_of_cpu(int cpu) { (void)cpu; return 0; }
int numa_run_on_node(int node) { (void)node; return 0; }
void *numa_alloc_onnode(size_t size, int node) { (void)node; return malloc(size); }
void numa_free(void *mem, size_t size) { (void)size; free(mem); }
int numa_num_configured_cpus(void) { return (int)ncpu(); }

struct bitmask *numa_allocate_cpumask(void) {
    struct bitmask *b = calloc(1, sizeof *b);
    if (!b) return NULL;
    b->size = 64;
    b->maskp = calloc(1, sizeof(unsigned long));
    if (!b->maskp) { free(b); return NULL; }
    return b;
}
void numa_bitmask_free(struct bitmask *b) { if (b) { free(b->maskp); free(b); } }
int numa_bitmask_isbitset(const struct bitmask *b, unsigned int n) { return n < b->size && ((*b->maskp >> n) & 1ul); }
struct bitmask *numa_bitmask_clearbit(struct bitmask *b, unsigned int n) { if (n < b->size) *b->maskp &= ~(1ul << n); return b; }
struct bitmask *numa_bitmask_setbit(struct bitmask *b, unsigned int n) { if (n < b->size) *b->maskp |= 1ul << n; return b; }
unsigned int numa_bitmask_weight(const struct bitmask *b) { return (unsigned)__builtin_popcountl(*b->maskp); }
int numa_sched_getaffinity(pid_t pid, struct bitmask *mask) {
    (void)pid;
    *mask->maskp = (ncpu() >= 64) ? ~0ul : ((1ul << ncpu()) - 1ul);
    return 0;
}
int numa_sched_setaffinity(pid_t pid, struct bitmask *mask) {
    (void)pid;
    return ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)*mask->maskp) == -1 ? -1 : 0;
}
/* "N", "N-M" and comma lists; "all" or empty = every CPU */
static struct bitmask *parse(const char *s) {
    struct bitmask *b = numa_allocate_cpumask();
    if (!b) return NULL;
    if (!s || !*s || s[0] == 'a') { numa_sched_getaffinity(0, b); return b; }
    while (*s) {
        char *end;
        long lo = strtol(s, &end, 10), hi = lo;
        if (end == s) { numa_bitmask_free(b); return NULL; }
        if (*end == '-') { s = end + 1; hi = strtol(s, &end, 10); }
        for (long i = lo; i <= hi && i < 64; i++) if (i >= 0 && (unsigned)i < ncpu()) numa_bitmask_setbit(b, (unsigned)i);
        s = (*end == ',') ? end + 1 : end;
        if (*end && *end != ',') break;
    }
    return b;
}
struct bitmask *numa_parse_cpustring(const char *s) { return parse(s); }
struct bitmask *numa_parse_cpustring_all(const char *s) { return parse(s); }

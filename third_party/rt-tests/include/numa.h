/* qgate QNX 8.0 port shim: the libnuma calls rt-tests makes, for a single NUMA node (QNX x86_64 under QEMU). */
#ifndef QGATE_NUMA_H
#define QGATE_NUMA_H
#include <stdlib.h>
#include <string.h>
#include <sys/types.h>
struct bitmask { unsigned long size; unsigned long *maskp; };
int numa_available(void);
int numa_node_of_cpu(int cpu);
int numa_run_on_node(int node);
void *numa_alloc_onnode(size_t size, int node);
void numa_free(void *mem, size_t size);
struct bitmask *numa_allocate_cpumask(void);
void numa_bitmask_free(struct bitmask *b);
int numa_bitmask_isbitset(const struct bitmask *b, unsigned int n);
struct bitmask *numa_bitmask_clearbit(struct bitmask *b, unsigned int n);
struct bitmask *numa_bitmask_setbit(struct bitmask *b, unsigned int n);
unsigned int numa_bitmask_weight(const struct bitmask *b);
int numa_sched_getaffinity(pid_t pid, struct bitmask *mask);
int numa_sched_setaffinity(pid_t pid, struct bitmask *mask);
struct bitmask *numa_parse_cpustring(const char *s);
struct bitmask *numa_parse_cpustring_all(const char *s);
int numa_num_configured_cpus(void);
#endif

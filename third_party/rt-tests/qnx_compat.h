/* qgate: minimal glue to build rt-tests (GPL-2.0) programs unmodified on QNX 8.0.
 * Linux CPU-affinity calls map to ThreadCtl(_NTO_TCTL_RUNMASK); syscall() only knows gettid. */
#ifndef QGATE_QNX_COMPAT_H
#define QGATE_QNX_COMPAT_H
#include <sched.h>
#include <sys/types.h>
#ifndef CPU_SETSIZE
#define CPU_SETSIZE 32
typedef struct { unsigned bits; } cpu_set_t;
#define CPU_ZERO(s) ((s)->bits = 0u)
#define CPU_SET(c, s) ((s)->bits |= (1u << (c)))
#define CPU_CLR(c, s) ((s)->bits &= ~(1u << (c)))
#define CPU_ISSET(c, s) (((s)->bits >> (c)) & 1u)
#define CPU_COUNT(s) __builtin_popcount((s)->bits)
#endif
/* Linux-only policies: used by rt-tests only to print names; values chosen not to clash with QNX policies */
#ifndef SCHED_BATCH
#define SCHED_BATCH 103
#endif
#ifndef SCHED_IDLE
#define SCHED_IDLE 105
#endif
#include <alloca.h>
#include <string.h>
#ifndef strdupa
#define strdupa(s) strcpy(alloca(strlen(s) + 1), (s))
#endif
/* cyclictest: its timer-signal mode (no -n) needs Linux SIGEV_THREAD_ID and is not supported here; run it with -n
 * (clock_nanosleep), the mode its own documentation recommends. These defines only let that file compile. */
#ifndef SIGEV_THREAD_ID
#define SIGEV_THREAD_ID 0
#endif
#define _sigev_un __sigev_un2
#define _tid __sigev_memop
#ifndef RLIMIT_RTPRIO
#define RLIMIT_RTPRIO RLIMIT_CPU
#endif
#include <sys/resource.h>
int sched_setaffinity(pid_t pid, size_t sz, const cpu_set_t *set);
int sched_getaffinity(pid_t pid, size_t sz, cpu_set_t *set);
int pthread_setaffinity_np(pthread_t t, size_t sz, const cpu_set_t *set);
int pthread_attr_setaffinity_np(void *attr, size_t sz, const cpu_set_t *set);
#endif

/* qgate: QNX 8.0 implementations behind qnx_compat.h (Apache-2.0, part of qgate). */
#include <errno.h>
#include <stdarg.h>
#include <pthread.h>
#include <sys/neutrino.h>
#include <sys/syspage.h>
#include "qnx_compat.h"
#include "include/sys/syscall.h"

long syscall(long number, ...)
{
	if (number == SYS_gettid)
		return pthread_self();
	errno = ENOSYS;
	return -1;
}

int sched_setaffinity(pid_t pid, size_t sz, const cpu_set_t *set)
{
	(void)pid; (void)sz;  /* QNX: run mask of the calling thread */
	if (ThreadCtl(_NTO_TCTL_RUNMASK, (void *)(uintptr_t)set->bits) == -1)
		return -1;
	return 0;
}

int sched_getaffinity(pid_t pid, size_t sz, cpu_set_t *set)
{
	(void)pid; (void)sz;
	set->bits = (1u << _syspage_ptr->num_cpu) - 1u;
	return 0;
}

int pthread_setaffinity_np(pthread_t t, size_t sz, const cpu_set_t *set)
{
	(void)t;
	return sched_setaffinity(0, sz, set) ? errno : 0;
}

int pthread_attr_setaffinity_np(void *attr, size_t sz, const cpu_set_t *set)
{
	(void)attr; (void)sz; (void)set;  /* threads inherit the creator's run mask on QNX */
	return 0;
}

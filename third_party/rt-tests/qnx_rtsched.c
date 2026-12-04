/* qgate: rt-tests' sched_setattr()/sched_getattr() are Linux syscalls (SCHED_DEADLINE); not on QNX. */
#include <errno.h>
#include "rt-sched.h"
int sched_setattr(pid_t pid, const struct sched_attr *attr, unsigned int flags)
{ (void)pid; (void)attr; (void)flags; errno = ENOSYS; return -1; }
int sched_getattr(pid_t pid, struct sched_attr *attr, unsigned int size, unsigned int flags)
{ (void)pid; (void)attr; (void)size; (void)flags; errno = ENOSYS; return -1; }

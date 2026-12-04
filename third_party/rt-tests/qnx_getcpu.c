/* qgate: get_cpu() for rt-tests programs that print the CPU a thread ran on (pmqtest). Apache-2.0, part of qgate.
 * rt-get_cpu.h falls back to a function pointer when there is no getcpu syscall or glibc; QNX answers directly. */
#include <sys/neutrino.h>

static int qnx_get_cpu(void)
{
	return (int)SchedGetCpuNum();
}

int (*get_cpu)(void) = qnx_get_cpu;
int (*get_cpu_vdsop)(unsigned int *, unsigned int *, void *);
int get_cpu_setup(void) { return 0; }

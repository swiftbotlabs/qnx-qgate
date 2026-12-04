/* qgate QNX 8.0 port shim for rt-tests: QNX has no Linux syscall(2). */
#ifndef QGATE_SYS_SYSCALL_H
#define QGATE_SYS_SYSCALL_H
#define SYS_gettid 186
#define __NR_clock_nanosleep 230
long syscall(long number, ...);
#endif

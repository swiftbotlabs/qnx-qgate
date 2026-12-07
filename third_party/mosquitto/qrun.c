/* qrun: start one program at a chosen QNX priority, after a delay, and stop it after a time limit.
 *
 *   qrun [-p PRIO] [-d DELAY_MS] [-t LIMIT_S] /abs/path/program [args...]
 *
 * qgate's scenario runner (scripts/retrace.py) waits for every program of a scenario to exit. A broker such as
 * mosquitto never exits by itself, and clients must start after it is listening, at the priorities a real system
 * would give them. qrun does only that: it sleeps DELAY_MS, forks, sets the child's priority (the calling thread's
 * scheduling policy is kept) and execs the program. After LIMIT_S seconds it sends SIGTERM (mosquitto shuts down
 * cleanly on it), and SIGKILL 2 s later if the program is still there.
 * Exit status: the program's own; 0 when it exited 0 after qrun's SIGTERM; 128+N when signal N ended it otherwise;
 * 125 for a usage or start-up error. It prints one line '[qrun: PROGRAM exit N]' on stderr when the program ends.
 * Part of qgate (Apache-2.0). It is glue for the test scenarios, not part of the program under test.
 */
#include <errno.h>
#include <pthread.h>
#include <sched.h>
#include <signal.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <sys/wait.h>
#include <time.h>
#include <unistd.h>

static long num(const char *s, long lo, long hi, const char *what)
{
	char *end;
	long v;
	errno = 0;
	v = strtol(s, &end, 10);
	if (errno || *s == '\0' || *end != '\0' || v < lo || v > hi) {
		fprintf(stderr, "qrun: %s must be %ld..%ld\n", what, lo, hi);
		exit(125);
	}
	return v;
}

static pid_t child;
static volatile sig_atomic_t stopped;

/* the handler itself stops the child (kill() and alarm() are async-signal-safe), so no wake-up can be lost */
static void on_alarm(int sig)
{
	(void)sig;
	if (stopped < 2) {
		kill(child, stopped ? SIGKILL : SIGTERM);
		stopped++;
		if (stopped == 1)
			alarm(2);
	}
}

static void sleep_ms(long ms)
{
	struct timespec ts = { ms / 1000, (ms % 1000) * 1000000L };
	while (nanosleep(&ts, &ts) == -1 && errno == EINTR) {
	}
}

int main(int argc, char **argv)
{
	long prio = 0, delay_ms = 0, limit_s = 0;
	int opt, status = 0;
	pid_t pid;

	while ((opt = getopt(argc, argv, "+p:d:t:")) != -1) {
		switch (opt) {
		case 'p': prio = num(optarg, 1, 63, "-p PRIO"); break;
		case 'd': delay_ms = num(optarg, 0, 60000, "-d DELAY_MS"); break;
		case 't': limit_s = num(optarg, 1, 600, "-t LIMIT_S"); break;
		default:
			fprintf(stderr, "usage: qrun [-p PRIO] [-d DELAY_MS] [-t LIMIT_S] /abs/path/program [args...]\n");
			return 125;
		}
	}
	if (optind >= argc || argv[optind][0] != '/') {
		fprintf(stderr, "qrun: give the program as an absolute path\n");
		return 125;
	}
	if (delay_ms)
		sleep_ms(delay_ms);
	pid = fork();
	if (pid == -1) {
		perror("qrun: fork");
		return 125;
	}
	if (pid == 0) {
		if (prio) {
			int policy;
			struct sched_param sp;
			if (pthread_getschedparam(pthread_self(), &policy, &sp) != 0)
				_exit(125);
			sp.sched_priority = (int)prio;
			if (pthread_setschedparam(pthread_self(), policy, &sp) != 0) {
				fprintf(stderr, "qrun: cannot set priority %ld\n", prio);
				_exit(125);
			}
		}
		execv(argv[optind], &argv[optind]);
		fprintf(stderr, "qrun: cannot run %s: %s\n", argv[optind], strerror(errno));
		_exit(125);
	}
	/* SIGALRM interrupts waitpid() (no SA_RESTART): first the time limit, then the 2 s grace before SIGKILL */
	child = pid;
	if (limit_s) {
		struct sigaction sa;
		memset(&sa, 0, sizeof sa);
		sa.sa_handler = on_alarm;
		sigemptyset(&sa.sa_mask);
		sigaction(SIGALRM, &sa, NULL);
		alarm((unsigned)limit_s);
	}
	for (;;) {
		pid_t r = waitpid(pid, &status, 0);
		if (r == pid)
			break;
		if (r == -1 && errno != EINTR) {
			perror("qrun: waitpid");
			return 125;
		}
	}
	int rc = 125;
	if (WIFEXITED(status))
		rc = WEXITSTATUS(status);
	else if (WIFSIGNALED(status))
		rc = (stopped == 1 && WTERMSIG(status) == SIGTERM) ? 0 : 128 + WTERMSIG(status);
	/* one status line on stderr, so the scenario's log shows how each background program ended */
	fprintf(stderr, "[qrun: %s exit %d%s]\n", argv[optind], rc, stopped ? ", stopped at the time limit" : "");
	return rc;
}

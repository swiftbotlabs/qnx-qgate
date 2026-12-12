/* cbswap: a threaded MQTT client for the Mosquitto upstream before/after scenario (qgate glue, Apache-2.0).
 *
 *   cbswap [-s SECONDS] [-t TOPIC] [-H HOST] [-P PORT]
 *
 * A common shape for a threaded libmosquitto client:
 *   - mosquitto_loop_start() runs the network loop thread; its on_message handler takes the application's own lock
 *     (app_lock) to update shared state;
 *   - the control thread (main) switches the message handler at run time, under the same app_lock, with
 *     mosquitto_message_callback_set() (in libmosquitto every callback setter takes its internal callback_mutex).
 * The network thread runs one priority above the control thread, as a real-time client usually arranges it.
 *
 * libmosquitto 2.0.20 and older run on_message with their internal callback_mutex held. If a message arrives while
 * the control thread holds app_lock, the network thread takes callback_mutex and waits for app_lock, and the control
 * thread then waits for callback_mutex: neither can move. 2.0.21 copies the handler pointer under callback_mutex and
 * releases it before calling the handler, so the same program runs on. Nothing in this file is version specific:
 * the same source is linked against each unmodified release (third_party/mosquitto/build.sh).
 *
 * Exit status: 0 = messages and handler switches kept flowing until the end of the run; 3 = the watchdog saw no
 * progress at all for the last second of the run (stalled); 2 = could not connect or subscribe. One summary line on
 * stdout either way.
 */
#include <errno.h>
#include <mosquitto.h>
#include <pthread.h>
#include <sched.h>
#include <stdatomic.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>
#include <unistd.h>

static pthread_mutex_t app_lock = PTHREAD_MUTEX_INITIALIZER;
static atomic_long msgs, swaps;
static long shared_state;            /* what the handlers update under app_lock */

static double now(void)
{
	struct timespec ts;
	clock_gettime(CLOCK_MONOTONIC, &ts);
	return ts.tv_sec + ts.tv_nsec / 1e9;
}

static void spin_us(long us)          /* stands for a little work done while app_lock is held */
{
	double end = now() + us / 1e6;
	while(now() < end){
	}
}

static void on_msg_a(struct mosquitto *m, void *o, const struct mosquitto_message *msg)
{
	(void)m; (void)o; (void)msg;
	pthread_mutex_lock(&app_lock);
	shared_state += 1;
	pthread_mutex_unlock(&app_lock);
	atomic_fetch_add(&msgs, 1);
}

static void on_msg_b(struct mosquitto *m, void *o, const struct mosquitto_message *msg)
{
	(void)m; (void)o; (void)msg;
	pthread_mutex_lock(&app_lock);
	shared_state += 2;
	pthread_mutex_unlock(&app_lock);
	atomic_fetch_add(&msgs, 1);
}

struct wd { double start, seconds; };

static void *watchdog(void *arg)
{
	struct wd *w = arg;
	long last_m = -1, last_s = -1;
	double last_change = now();
	for(;;){
		usleep(100000);
		long m = atomic_load(&msgs), s = atomic_load(&swaps);
		if(m != last_m || s != last_s){
			last_m = m; last_s = s; last_change = now();
		}
		if(now() - w->start > w->seconds + 1.0){
			/* the control thread should have finished by now */
			if(now() - last_change >= 1.0){
				printf("cbswap: STALLED: messages=%ld switches=%ld, no progress for %.1f s\n", m, s,
						now() - last_change);
				fflush(stdout);
				_exit(3);
			}
		}
	}
	return NULL;
}

int main(int argc, char **argv)
{
	const char *host = "127.0.0.1", *topic = "cb/x";
	int port = 1883, opt;
	double seconds = 5;
	while((opt = getopt(argc, argv, "s:t:H:P:")) != -1){
		switch(opt){
			case 's': seconds = atof(optarg); break;
			case 't': topic = optarg; break;
			case 'H': host = optarg; break;
			case 'P': port = atoi(optarg); break;
			default:
				fprintf(stderr, "usage: cbswap [-s SECONDS] [-t TOPIC] [-H HOST] [-P PORT]\n");
				return 2;
		}
	}
	if(seconds <= 0 || seconds > 60) seconds = 5;

	mosquitto_lib_init();
	struct mosquitto *mosq = mosquitto_new("cbswap", true, NULL);
	if(!mosq) return 2;
	mosquitto_message_callback_set(mosq, on_msg_a);
	if(mosquitto_connect(mosq, host, port, 30) != MOSQ_ERR_SUCCESS
			|| mosquitto_subscribe(mosq, NULL, topic, 0) != MOSQ_ERR_SUCCESS){
		fprintf(stderr, "cbswap: cannot connect/subscribe to %s:%d\n", host, port);
		return 2;
	}

	/* the network thread inherits our priority; the watchdog runs above both */
	int policy;
	struct sched_param sp;
	pthread_getschedparam(pthread_self(), &policy, &sp);
	int prio = sp.sched_priority;
	struct wd w = { now(), seconds };
	pthread_t wt;
	pthread_attr_t wa;
	pthread_attr_init(&wa);
	pthread_attr_setinheritsched(&wa, PTHREAD_EXPLICIT_SCHED);
	pthread_attr_setschedpolicy(&wa, policy);
	struct sched_param wsp = { .sched_priority = prio + 2 };
	pthread_attr_setschedparam(&wa, &wsp);
	if(pthread_create(&wt, &wa, watchdog, &w) != 0) return 2;
	if(mosquitto_loop_start(mosq) != MOSQ_ERR_SUCCESS) return 2;
	pthread_setschedprio(pthread_self(), prio - 1);      /* control thread one below the network thread */

	double end = w.start + seconds;
	long n = 0;
	while(now() < end){
		pthread_mutex_lock(&app_lock);
		spin_us(300);
		mosquitto_message_callback_set(mosq, (n & 1) ? on_msg_a : on_msg_b);
		pthread_mutex_unlock(&app_lock);
		n++;
		atomic_fetch_add(&swaps, 1);
		usleep(2000);
	}
	mosquitto_disconnect(mosq);
	mosquitto_loop_stop(mosq, false);
	mosquitto_destroy(mosq);
	mosquitto_lib_cleanup();
	printf("cbswap: OK: messages=%ld switches=%ld\n", atomic_load(&msgs), atomic_load(&swaps));
	return 0;
}

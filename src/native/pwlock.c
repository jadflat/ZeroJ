/* 0.8.37: LD_PRELOAD for ZeroJ's own pw-cat players only (set in their Popen env, never globally).
   A detached thread locks the player's pages that are mapped by then (mlockall MCL_CURRENT, no
   MCL_FUTURE, so later allocations can never fail on the memlock limit). Locked pages cannot go to
   swap, so the player never waits on a major fault mid-cycle. Over the limit it simply fails: the
   player runs as before. Tried at 2 s and 8 s (after PipeWire has mapped its buffers). */
#include <pthread.h>
#include <sys/mman.h>
#include <unistd.h>

static void *pwlock_run(void *arg) {
    (void)arg;
    sleep(2);
    mlockall(MCL_CURRENT);
    sleep(6);
    mlockall(MCL_CURRENT);
    return 0;
}

__attribute__((constructor)) static void pwlock_init(void) {
    pthread_t t;
    pthread_attr_t a;
    pthread_attr_init(&a);
    pthread_attr_setdetachstate(&a, PTHREAD_CREATE_DETACHED);
    pthread_attr_setstacksize(&a, 65536);
    pthread_create(&t, &a, pwlock_run, 0);
    pthread_attr_destroy(&a);
}

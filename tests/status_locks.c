/*
 * The supervisor's status lines while a thread waits for memory with a lock of
 * the textures' or the pools' tables held. nvn.c's raw_summary, pend_summary
 * and back_summary and nvn_dk.c's gb_status are the real ones, cut from the
 * sources by tests/test_status_locks.py.
 *
 * A thread takes the lock and touches memory that is not there: it waits for a
 * reclaim pass, WAIT_MS at most (the exception entry waits about 2 s,
 * O2N_COMMIT_OOM_TRIES). The supervisor is at a status line then, and its next
 * step is the pass. The wait must not end in vain.
 */
#define _GNU_SOURCE
#include <pthread.h>
#include <sched.h>
#include <stdarg.h>
#include <stdbool.h>
#include <stdint.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <time.h>

#include "o2n/giveback.h"
#include "o2n/spin.h"

#define WAIT_MS 1500u

void o2n_spin_yield(void)
{
    sched_yield();
}

static char g_line[2048];

__attribute__((format(printf, 1, 2))) static void note(const char *f, ...)
{
    va_list ap;
    va_start(ap, f);
    vsnprintf(g_line, sizeof(g_line), f, ap);
    va_end(ap);
}
#define O2N_INFO(...) note(__VA_ARGS__)
#define O2N_INFO_LONG(...) note(__VA_ARGS__)
#define NOCPU_PEND_SWEEPS 4096u

/* nvn.c */
static O2nSpin g_raw_lock = O2N_SPIN_INIT, g_nocpu_lock = O2N_SPIN_INIT;
static uint32_t g_raw_n;
static uint64_t g_raw_made, g_raw_done, g_raw_bytes, g_raw_gone, g_raw_full, g_raw_split,
    g_raw_alias, g_raw_copies, g_raw_logged, g_raw_init_logged;
static uint64_t g_raw_init_done, g_raw_init_bytes, g_raw_init_again, g_raw_init_flushed,
    g_raw_init_rewritten, g_raw_init_overlaps, g_raw_init_grown, g_raw_taken,
    g_raw_init_noted_flush;
static bool g_nvn_raw_bind; /* off: its line comes after the one looked for */
static uint64_t g_raw_bind_n, g_raw_bind_gobs, g_raw_bind_more, g_raw_bind_full, g_raw_bind_busy,
    g_raw_bind_again, g_raw_bind_img, g_raw_bind_now, g_raw_bind_then, g_raw_bind_ns;
static uint32_t g_pend_n;
static uint64_t g_pend_made, g_pend_late, g_pend_late_bytes, g_pend_gaveup, g_pend_gaveup_pages,
    g_pend_stopped, g_pend_full;
static uint64_t g_nocpu_back_bytes;
static uint32_t g_nocpu_back_pools;

/* nvn_dk.c */
static O2nSpin g_keep_lock = O2N_SPIN_INIT;
static bool g_gb_up = true;
O2nGiveback g_o2n_gb;
O2nGbKeep g_o2n_gb_keep;
static uint64_t g_fin_kept, g_code_drop, g_drop_hit_bytes, g_keep_noted, g_keep_ns, g_keep_given,
    g_keep_hit_bytes, g_lost_hit_bytes, g_lost_tex_bytes;
static uint32_t g_drop_hits, g_keep_pools, g_keep_hits, g_lost_hits, g_lost_tex;

static void o2n_nvn_shader_cache_stats(uint32_t *used, uint32_t *full)
{
    *used = *full = 0;
}

#include "raw_summary.inc"
#include "pend_back.inc"
#include "gb_status.inc"

static uint64_t now_ms(void)
{
    struct timespec t;
    clock_gettime(CLOCK_MONOTONIC, &t);
    return (uint64_t)t.tv_sec * 1000u + (uint64_t)t.tv_nsec / 1000000u;
}

static int g_given;

typedef struct {
    O2nSpin *lock;
    int holds;
    bool served;
} Waiter;

static void *waiter(void *arg)
{
    Waiter *w = arg;
    o2n_spin_lock(w->lock);
    __atomic_store_n(&w->holds, 1, __ATOMIC_RELEASE);
    const uint64_t t0 = now_ms();
    while (!(w->served = __atomic_load_n(&g_given, __ATOMIC_ACQUIRE)) && now_ms() - t0 < WAIT_MS) {
        struct timespec t = {0, 1000000};
        nanosleep(&t, NULL);
    }
    o2n_spin_unlock(w->lock);
    return NULL;
}

/* Whether the thread got its memory; what: text of the line the status wrote. */
static bool round_of(const char *name, O2nSpin *lock, void (*status)(void), const char *what)
{
    Waiter w = {.lock = lock};
    pthread_t t;
    g_line[0] = 0;
    __atomic_store_n(&g_given, 0, __ATOMIC_RELEASE);
    if (pthread_create(&t, NULL, waiter, &w)) {
        abort();
    }
    while (!__atomic_load_n(&w.holds, __ATOMIC_ACQUIRE)) {
        sched_yield();
    }
    const uint64_t t0 = now_ms();
    status();
    const uint64_t took = now_ms() - t0;
    __atomic_store_n(&g_given, 1, __ATOMIC_RELEASE); /* the reclaim pass */
    pthread_join(t, NULL);
    const bool line = strstr(g_line, what) != NULL;
    printf("%s: the status took %lu ms, the thread %s%s\n", name, (unsigned long)took,
           w.served ? "got its memory" : "WAITED IN VAIN", line ? "" : "; NO LINE");
    return w.served && line;
}

static void raw(void)
{
    raw_summary(false);
}

static void pend(void)
{
    pend_summary(false);
}

static void back(void)
{
    back_summary(false);
}

int main(void)
{
    g_raw_made = 3352;
    g_raw_init_done = 3300;
    g_raw_n = 3529;
    g_pend_made = 7;
    g_pend_n = 5;
    g_nocpu_back_bytes = 8663u << 10;
    g_nocpu_back_pools = 3;
    g_o2n_gb.given = 480ull << 20;
    g_keep_noted = 8ull << 20;
    g_o2n_gb_keep.bytes = 8ull << 20;
    g_o2n_gb_keep.n = 9;
    bool ok = round_of("raw_summary", &g_raw_lock, raw, "3300 converted");
    ok &= round_of("pend_summary", &g_nocpu_lock, pend, "still waiting 5");
    ok &= round_of("back_summary", &g_nocpu_lock, back, "8663 KiB in 3 pools");
    ok &= round_of("gb_status", &g_keep_lock, gb_status, "8 MiB of data kept now (9 runs");
    /* A second look with nothing new: no line. */
    g_line[0] = 0;
    raw_summary(false);
    back_summary(false);
    gb_status();
    ok &= !g_line[0];
    puts(ok ? "status locks passed" : "status locks FAILED");
    return ok ? 0 : 1;
}

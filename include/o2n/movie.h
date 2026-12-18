#pragma once

/*
 * nn::movie's Decoder, taken over (src/runtime/movie.c, movie_vpx.c).
 *
 * The SDK's movie library decodes video on the Switch 2's hardware decoder,
 * through a driver interface a Switch 1 does not have. The runtime replaces
 * every exported movie::Decoder method (found by symbol, like the graphics
 * hooks) and decodes VP8 / VP9 with libvpx on its own threads. The SDK's
 * demuxer (movie::Extractor) and buffers stay the game's: the decoder calls
 * the SDK's own movie::Buffer / movie::MediaData functions and signals the
 * client's events with nn::os::SignalEvent.
 *
 * The hooks are installed only when every Decoder method and every SDK
 * function below is found, so the game never mixes the SDK's decoder with
 * the runtime's.
 */

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>

#include "o2n/hook.h"

/* Runtime addresses of the SDK functions the decoder calls. */
typedef struct {
    uint64_t vtable; /* movie::Decoder's vtable (an object points 0x10 past it) */
    uint64_t signal_event;
    uint64_t create_thread; /* nn::os::CreateThread, 6 arguments */
    uint64_t start_thread;
    uint64_t set_thread_name;
    uint64_t buf_set_data, buf_set_range, buf_data, buf_size, buf_capacity, buf_nvn_sync;
    uint64_t md_set_i32, md_set_rect, md_find_i32, md_find_buf;
} O2nMovieSdk;

typedef O2nHookSym O2nMovieSym; /* fields of O2nMovieSdk */

extern const O2nMovieSym g_o2n_movie_syms[];
extern const uint32_t g_o2n_movie_sym_count;
extern const O2nHookDef g_o2n_movie_hooks[];
extern const uint32_t g_o2n_movie_hook_count;

/* Boot, launcher thread: keeps the SDK addresses (call before the hooks are
   installed). */
void o2n_movie_set_sdk(const O2nMovieSdk *sdk);
/* Boot, launcher thread, outside virtmemLock: starts the decoder's worker.
   Without it every decoder the game makes fails (logged). */
bool o2n_movie_start(void);

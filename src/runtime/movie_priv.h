#pragma once

/*
 * State shared by the movie decoder's two halves:
 *  - movie.c: the movie::Decoder methods, on the game's threads (no libnx
 *    or newlib other than memcpy / memset / memmove), and the event
 *    notifier, a thread the SDK made;
 *  - movie_vpx.c: the worker, a libnx thread that runs libvpx (and its
 *    threads) and every reset of a decoder.
 *
 * A decoder's queues and slots (O2nMvCore) are guarded by its spinlock.
 * Resets go to the worker as requests (req), so no packet is being decoded
 * while the queues are cleared.
 */

#include <stdbool.h>
#include <stdint.h>

#include "o2n/movie.h"
#include "o2n/movie_core.h"
#include "o2n/spin.h"

#define MV_MAX_DEC 4
/* An input buffer: a VP9 1080p packet is far smaller (nxnative's bound). */
#define MV_INCAP (4u << 20)
/* Codec-specific data (csd-0 / csd-1 from Configure, e.g. H.264 SPS/PPS). */
#define MV_CSD_MAX 1024u

#define MV_TYPE_AVC 1
#define MV_TYPE_VP8 2
#define MV_TYPE_VP9 3
#define MV_FMT_ABGR 3 /* 4-byte pixels in the client's texture (texture mode) */
#define MV_FMT_NV12 4
#define MV_MODE_CPU 1
#define MV_MODE_TEX 2

enum {
    MV_REQ_NONE,
    MV_REQ_FLUSH, /* queues and slots cleared, the codec kept */
    MV_REQ_CLOSE, /* the same, and the codec closed (made again at the next packet) */
    MV_REQ_FREE,  /* everything freed (destructor) */
};

typedef struct {
    O2nSpin lk;
    uint32_t key; /* 0 free, else index + 1 | generation << 8 (lk) */
    uint32_t gen;
    void *self;
    int32_t type, fmt, mode, prio;
    void **evc;  /* the client's DecoderEvents: read at signal time */
    void *ev[4]; /* the entries that were events at registration */
    int32_t w, h; /* picture size, fixed by the first packet (lk) */
    uint8_t csd[MV_CSD_MAX];
    uint32_t csd_len; /* codec config from Configure (csd-0 / csd-1) (lk) */
    bool fmt_sent; /* (lk) */
    O2nMvCore c;   /* (lk) */
    uint8_t *in[O2N_MV_NIN];
    /* Worker: one NV12 picture per slot, made at first use. */
    uint8_t *frm[O2N_MV_NOUT];
    uint32_t frm_cap[O2N_MV_NOUT];
    bool bt709, full; /* the last picture's colour (worker) */
    uint32_t req;     /* MV_REQ_*, back to 0 when done (address-waited) */
    O2nSpin rq;       /* one request at a time */
    /* Texture mode: the picture converted for the client's texture. */
    uint8_t *rgba;
    uint32_t rgba_cap;
    /* Statistics. */
    uint64_t dec_n, dec_ns, dec_max, cvt_ns; /* worker: libvpx, I420 to NV12 */
    uint64_t tex_n, rgb_ns, up_ns, up_max;   /* texture mode: to RGBA, upload */
    uint64_t pace_t0, pics;
    int64_t pace_pts0;
    uint32_t pace_n;
    uint32_t ncall[20];
    uint32_t once; /* errors logged once (bits) */
} O2nMovieDec;

typedef struct {
    O2nMovieSdk sdk;
    O2nMovieDec dec[MV_MAX_DEC];
    uint32_t work; /* worker wake counter (address-waited) */
    bool worker_up;
} O2nMovieState;

extern O2nMovieState g_o2n_movie;

/* movie.c, any thread. */
uint64_t o2n_movie_now(void);
void o2n_movie_post(O2nMovieDec *d, int32_t ev, uint64_t due);
void o2n_movie_wake_worker(void);
/* movie_vpx.c, launcher thread at boot. */
bool o2n_movie_worker_start(void);

#include <switch.h>
#include <errno.h>
#include <malloc.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

#include "movie_priv.h"
#include "vpx_glue.h"
#include "o2n/arena.h"
#include "o2n/log.h"
#include "o2n/yuv.h"

#include "vpx/vp8dx.h"
#include "vpx/vpx_decoder.h"
#include "vpx_util/vpx_thread.h"

#include <libavcodec/avcodec.h>
#include <libavutil/imgutils.h>
#include <libavutil/log.h>
#include <libavutil/mem.h>
#include <libavutil/pixfmt.h>

/* Reference FFmpeg's H.264 decoder directly and supply a single-codec registry
   so the linker never extracts allcodecs.o and its ~250 unused codecs. */
extern const AVCodec ff_h264_decoder;

const AVCodec *av_codec_iterate(void **opaque)
{
    uintptr_t i = (uintptr_t)*opaque;
    if (i == 0) {
        *opaque = (void *)1;
        return &ff_h264_decoder;
    }
    return NULL;
}

const AVCodec *avcodec_find_decoder(enum AVCodecID id)
{
    return id == AV_CODEC_ID_H264 ? &ff_h264_decoder : NULL;
}

const AVCodec *avcodec_find_decoder_by_name(const char *name)
{
    return name && strcmp(name, "h264") == 0 ? &ff_h264_decoder : NULL;
}

const AVCodec *avcodec_find_encoder(enum AVCodecID id)
{
    (void)id;
    return NULL;
}

const AVCodec *avcodec_find_encoder_by_name(const char *name)
{
    (void)name;
    return NULL;
}

/*
 * The movie decoder's worker (see movie_priv.h): a libnx thread that takes
 * queued packets, decodes them with libvpx (third_party/libvpx, its decoder
 * subset) into the decoder's NV12 slots, and carries out resets.
 *
 * libvpx's own threads (row-based multithreading and the loop filter) come
 * from vpx_get_worker_interface, defined here instead of libvpx's
 * vpx_thread.c: libnx threads spread over the application's three cores.
 * Its large allocations (reference frames through the frame buffer
 * callbacks, and every vpx_malloc of 256 KiB or more) come from the GPU
 * arena, so the runtime's 64 MiB newlib heap keeps room.
 */

/* Room to spare for libvpx (nxnative gives its decoder thread 1 MiB). From
   the newlib heap. */
#define WORKER_STACK (1u << 20)
#define VPX_STACK (512u << 10)
#define WORKER_PRIO 0x2C /* the game's default thread priority */
#define WORKER_CORES 0x7
#define BIG_VPX_ALLOC (256u << 10)
#define REPORT_PACKETS 300

static Thread g_worker;
static vpx_codec_ctx_t g_vpx[MV_MAX_DEC];
static bool g_vpx_on[MV_MAX_DEC];
static AVCodecContext *g_avc[MV_MAX_DEC];
static AVFrame *g_avf[MV_MAX_DEC];
static AVPacket *g_avp[MV_MAX_DEC];

/* --- vpx_malloc's heap: big blocks from the GPU arena -------------------------- */

/* vpx_mem.c is built with malloc / free renamed to these. */
void *o2n_vpx_malloc(size_t n);
void o2n_vpx_free(void *p);

void *o2n_vpx_malloc(size_t n)
{
    if (n >= BIG_VPX_ALLOC) {
        void *p = o2n_gpu_arena_alloc(64, n);
        if (p) {
            return p;
        }
    }
    return malloc(n);
}

void o2n_vpx_free(void *p)
{
    if (o2n_gpu_arena_owns(p)) {
        o2n_gpu_arena_free(p);
    } else {
        free(p);
    }
}

/* newlib declares sysconf, devkitA64's libc does not define it; libvpx's VP8
   decoder asks it for the processor count. An application has three cores. */
long sysconf(int name)
{
    if (name == _SC_NPROCESSORS_ONLN || name == _SC_NPROCESSORS_CONF) {
        return 3;
    }
    errno = EINVAL;
    return -1;
}

/* --- frame buffers (vpx_glue.h) ------------------------------------------------------ */

static O2nVpxFbSet g_fb[MV_MAX_DEC];
static O2nSpin g_fb_lk = O2N_SPIN_INIT;

int o2n_vpx_get_fb(void *priv, size_t min, vpx_codec_frame_buffer_t *fb)
{
    O2nVpxFbSet *set = priv;
    O2nVpxFb *pool = set->fb;
    o2n_spin_lock(&g_fb_lk);
    O2nVpxFb *e = NULL;
    for (int i = 0; i < O2N_VPX_FB_MAX && !e; i++) {
        if (pool[i].p && !pool[i].used && pool[i].size >= min) {
            e = &pool[i];
        }
    }
    if (!e) {
        /* An empty entry, else a free one too small (made again). */
        for (int i = 0; i < O2N_VPX_FB_MAX && !e; i++) {
            if (!pool[i].p) {
                e = &pool[i];
            }
        }
        for (int i = 0; i < O2N_VPX_FB_MAX && !e; i++) {
            if (!pool[i].used) {
                e = &pool[i];
                set->bytes -= e->size;
                o2n_gpu_arena_free(e->p);
                e->p = NULL;
            }
        }
        if (e) {
            /* libvpx: the callback zeroes what it allocates. */
            e->p = o2n_gpu_arena_alloc(64, min);
            e->size = e->p ? min : 0;
            if (e->p) {
                memset(e->p, 0, min);
                set->bytes += min;
            }
        }
    }
    bool ok = e && e->p;
    if (ok) {
        e->used = true;
        fb->data = e->p;
        fb->size = e->size;
        fb->priv = e;
    }
    size_t total = set->bytes;
    o2n_spin_unlock(&g_fb_lk);
    if (!ok) {
        O2N_ERR("%s: decoder %u: no frame buffer of %lu bytes (%lu MiB in frame buffers)",
                set->who, set->k, (unsigned long)min, (unsigned long)(total >> 20));
        return -1;
    }
    return 0;
}

int o2n_vpx_release_fb(void *priv, vpx_codec_frame_buffer_t *fb)
{
    (void)priv;
    O2nVpxFb *e = fb->priv;
    if (e) {
        o2n_spin_lock(&g_fb_lk);
        e->used = false;
        o2n_spin_unlock(&g_fb_lk);
    }
    return 0;
}

void o2n_vpx_fb_unuse(O2nVpxFbSet *s)
{
    o2n_spin_lock(&g_fb_lk);
    for (int i = 0; i < O2N_VPX_FB_MAX; i++) {
        s->fb[i].used = false;
    }
    o2n_spin_unlock(&g_fb_lk);
}

void o2n_vpx_fb_free_all(O2nVpxFbSet *s)
{
    o2n_spin_lock(&g_fb_lk);
    for (int i = 0; i < O2N_VPX_FB_MAX; i++) {
        o2n_gpu_arena_free(s->fb[i].p);
        s->fb[i] = (O2nVpxFb){0};
    }
    s->bytes = 0;
    o2n_spin_unlock(&g_fb_lk);
}

uint32_t o2n_vpx_fb_count(const O2nVpxFbSet *s)
{
    uint32_t n = 0;
    for (int i = 0; i < O2N_VPX_FB_MAX; i++) {
        n += s->fb[i].p != NULL;
    }
    return n;
}

/* --- libvpx's threads ------------------------------------------------------------------ */

struct VPxWorkerImpl {
    Thread t;
    Mutex m;
    CondVar c;
};

static uint32_t g_vt_next;

static void vt_execute(VPxWorker *w)
{
    if (w->hook) {
        w->had_error |= !w->hook(w->data1, w->data2);
    }
}

static void vt_loop(void *arg)
{
    VPxWorker *w = arg;
    struct VPxWorkerImpl *im = w->impl_;
    mutexLock(&im->m);
    for (;;) {
        while (w->status_ == VPX_WORKER_STATUS_OK) {
            condvarWait(&im->c, &im->m);
        }
        if (w->status_ != VPX_WORKER_STATUS_WORKING) {
            break; /* NOT_OK: end */
        }
        /* While WORKING the owner waits for OK and changes nothing. */
        mutexUnlock(&im->m);
        vt_execute(w);
        mutexLock(&im->m);
        w->status_ = VPX_WORKER_STATUS_OK;
        condvarWakeAll(&im->c);
    }
    mutexUnlock(&im->m);
}

static void vt_change(VPxWorker *w, VPxWorkerStatus st)
{
    struct VPxWorkerImpl *im = w->impl_;
    if (!im) {
        return;
    }
    mutexLock(&im->m);
    if (w->status_ >= VPX_WORKER_STATUS_OK) {
        while (w->status_ != VPX_WORKER_STATUS_OK) {
            condvarWait(&im->c, &im->m);
        }
        if (st != VPX_WORKER_STATUS_OK) {
            w->status_ = st;
            condvarWakeAll(&im->c);
        }
    }
    mutexUnlock(&im->m);
}

static void vt_init(VPxWorker *w)
{
    memset(w, 0, sizeof(*w));
    w->status_ = VPX_WORKER_STATUS_NOT_OK;
}

static int vt_sync(VPxWorker *w)
{
    vt_change(w, VPX_WORKER_STATUS_OK);
    return !w->had_error;
}

static int vt_reset(VPxWorker *w)
{
    w->had_error = 0;
    if (w->status_ >= VPX_WORKER_STATUS_OK) {
        return w->status_ > VPX_WORKER_STATUS_OK ? vt_sync(w) : 1;
    }
    struct VPxWorkerImpl *im = calloc(1, sizeof(*im));
    if (!im) {
        return 0;
    }
    mutexInit(&im->m);
    condvarInit(&im->c);
    w->impl_ = im;
    int core = (int)(g_vt_next++ % 3);
    Result rc = threadCreate(&im->t, vt_loop, w, NULL, VPX_STACK, WORKER_PRIO, core);
    if (R_SUCCEEDED(rc)) {
        svcSetThreadCoreMask(im->t.handle, -3, WORKER_CORES); /* keep the ideal core */
        w->status_ = VPX_WORKER_STATUS_OK; /* before it runs: it waits while OK */
        rc = threadStart(&im->t);
        if (R_FAILED(rc)) {
            threadClose(&im->t);
        }
    }
    if (R_FAILED(rc)) {
        O2N_ERR("movie: libvpx thread: 0x%x", rc);
        w->status_ = VPX_WORKER_STATUS_NOT_OK;
        w->impl_ = NULL;
        free(im);
        return 0;
    }
    return 1;
}

static void vt_launch(VPxWorker *w)
{
    vt_change(w, VPX_WORKER_STATUS_WORKING);
}

static void vt_end(VPxWorker *w)
{
    struct VPxWorkerImpl *im = w->impl_;
    if (im) {
        vt_change(w, VPX_WORKER_STATUS_NOT_OK);
        threadWaitForExit(&im->t);
        threadClose(&im->t);
        free(im);
        w->impl_ = NULL;
    }
    w->status_ = VPX_WORKER_STATUS_NOT_OK;
}

static VPxWorkerInterface g_wi = {vt_init, vt_reset, vt_sync, vt_launch, vt_execute, vt_end};

int vpx_set_worker_interface(const VPxWorkerInterface *wi)
{
    if (!wi || !wi->init || !wi->reset || !wi->sync || !wi->launch || !wi->execute ||
        !wi->end) {
        return 0;
    }
    g_wi = *wi;
    return 1;
}

const VPxWorkerInterface *vpx_get_worker_interface(void)
{
    return &g_wi;
}

/* --- decoding ---------------------------------------------------------------------------- */

static uint64_t now_ns(void)
{
    return armTicksToNs(armGetSystemTick());
}

static void codec_close(uint32_t k)
{
    if (g_vpx_on[k]) {
        vpx_codec_destroy(&g_vpx[k]);
        g_vpx_on[k] = false;
    }
    if (g_avc[k]) {
        avcodec_free_context(&g_avc[k]);
    }
    if (g_avf[k]) {
        av_frame_free(&g_avf[k]);
    }
    if (g_avp[k]) {
        av_packet_free(&g_avp[k]);
    }
    /* No codec, so no frame buffer is in use; they are kept for the next. */
    o2n_vpx_fb_unuse(&g_fb[k]);
}

/* --- H.264 (libavcodec ff_h264_decoder) ------------------------------------------------ */

#define AVC_THREADS 2

static void avc_buf_free(void *opaque, uint8_t *data)
{
    (void)opaque;
    if (!data) {
        return;
    }
    if (o2n_gpu_arena_owns(data)) {
        o2n_gpu_arena_free(data);
    } else {
        free(data);
    }
}

/* Keeps H.264 DPB reference frames in the GPU arena instead of the runtime's
   newlib heap (same idea as o2n_vpx_get_fb for libvpx). */
static int avc_get_buffer2(AVCodecContext *s, AVFrame *frame, int flags)
{
    if (s->codec_type != AVMEDIA_TYPE_VIDEO) {
        return avcodec_default_get_buffer2(s, frame, flags);
    }
    int w = frame->width;
    int h = frame->height;
    int stride_align[AV_NUM_DATA_POINTERS];
    avcodec_align_dimensions2(s, &w, &h, stride_align);
    if (av_image_fill_linesizes(frame->linesize, frame->format, w) < 0) {
        return avcodec_default_get_buffer2(s, frame, flags);
    }
    ptrdiff_t linesizes[4] = {0, 0, 0, 0};
    for (int i = 0; i < 4; i++) {
        if (frame->linesize[i] > 0) {
            int align = stride_align[i] > 64 ? stride_align[i] : 64;
            frame->linesize[i] = (frame->linesize[i] + align - 1) & ~(align - 1);
            linesizes[i] = frame->linesize[i];
        }
    }
    size_t sizes[4] = {0, 0, 0, 0};
    if (av_image_fill_plane_sizes(sizes, frame->format, h + 16, linesizes) < 0) {
        return avcodec_default_get_buffer2(s, frame, flags);
    }
    for (int i = 0; i < 4; i++) {
        frame->data[i] = NULL;
        frame->buf[i] = NULL;
    }
    frame->extended_data = frame->data;
    for (int i = 0; i < 4; i++) {
        if (!sizes[i]) {
            continue;
        }
        size_t alloc_sz = sizes[i] + 64 + AV_INPUT_BUFFER_PADDING_SIZE;
        uint8_t *p = o2n_gpu_arena_alloc(64, alloc_sz);
        if (!p) {
            p = memalign(64, alloc_sz);
        }
        if (!p) {
            av_frame_unref(frame);
            return AVERROR(ENOMEM);
        }
        memset(p, 0, alloc_sz);
        frame->buf[i] = av_buffer_create(p, alloc_sz, avc_buf_free, NULL, 0);
        if (!frame->buf[i]) {
            avc_buf_free(NULL, p);
            av_frame_unref(frame);
            return AVERROR(ENOMEM);
        }
        frame->data[i] = p;
    }
    return 0;
}

static bool avc_open(O2nMovieDec *d, uint32_t k, int w, int h)
{
    av_log_set_level(AV_LOG_QUIET);
    struct mallinfo m0 = mallinfo();
    AVCodecContext *ctx = avcodec_alloc_context3(&ff_h264_decoder);
    AVFrame *frm = av_frame_alloc();
    AVPacket *pkt = av_packet_alloc();
    if (!ctx || !frm || !pkt) {
        avcodec_free_context(&ctx);
        av_frame_free(&frm);
        av_packet_free(&pkt);
        O2N_ERR("movie: decoder %u: out of memory making H.264 decoder", k);
        return false;
    }
    ctx->width = w;
    ctx->height = h;
    ctx->thread_count = AVC_THREADS;
    /* Slice threading only (no FF_THREAD_FRAME): avoids a 1-frame pipeline delay
       that can stall clients like CRIWARE which omit BUFFER_FLAG_EOS at movie end. */
    ctx->thread_type = FF_THREAD_SLICE;
    ctx->get_buffer2 = avc_get_buffer2;

    uint8_t csd[MV_CSD_MAX];
    uint32_t csd_len = 0;
    o2n_spin_lock(&d->lk);
    if (d->csd_len > 0 && d->csd_len <= MV_CSD_MAX) {
        csd_len = d->csd_len;
        memcpy(csd, d->csd, csd_len);
    }
    o2n_spin_unlock(&d->lk);
    if (csd_len > 0) {
        ctx->extradata = av_mallocz(csd_len + AV_INPUT_BUFFER_PADDING_SIZE);
        if (ctx->extradata) {
            memcpy(ctx->extradata, csd, csd_len);
            ctx->extradata_size = (int)csd_len;
        }
    }

    int err = avcodec_open2(ctx, &ff_h264_decoder, NULL);
    if (err < 0) {
        O2N_ERR("movie: decoder %u: avcodec_open2(H.264) failed (%d)", k, err);
        avcodec_free_context(&ctx);
        av_frame_free(&frm);
        av_packet_free(&pkt);
        return false;
    }
    g_avc[k] = ctx;
    g_avf[k] = frm;
    g_avp[k] = pkt;
    struct mallinfo m1 = mallinfo();
    O2N_INFO("movie: decoder %u: libavcodec H.264 decoder, %d threads (active 0x%x), csd %u B; "
             "newlib heap in use %lu -> %lu KiB",
             k, ctx->thread_count, ctx->active_thread_type, csd_len,
             (unsigned long)(m0.uordblks >> 10), (unsigned long)(m1.uordblks >> 10));
    return true;
}

static bool avc_convert_frame(O2nMovieDec *d, uint32_t k, const AVFrame *frm, int32_t s, int w,
                              int h)
{
    if (frm->format != AV_PIX_FMT_YUV420P && frm->format != AV_PIX_FMT_YUVJ420P) {
        if (!(d->once & (1u << 17))) {
            d->once |= 1u << 17;
            O2N_ERR("movie: decoder %u: H.264 picture format %d is not 8-bit 4:2:0; no picture",
                    k, frm->format);
        }
        return false;
    }
    if ((frm->width != w || frm->height != h) && !(d->once & (1u << 18))) {
        d->once |= 1u << 18;
        O2N_ERR("movie: decoder %u: H.264 picture %d x %d does not match the output %d x %d "
                "(first case): cropped / padded",
                k, frm->width, frm->height, w, h);
    }
    d->bt709 = frm->colorspace == AVCOL_SPC_BT709 ||
               (frm->colorspace == AVCOL_SPC_UNSPECIFIED && h >= 720);
    d->full = frm->color_range == AVCOL_RANGE_JPEG || frm->format == AV_PIX_FMT_YUVJ420P;
    uint32_t need = (uint32_t)o2n_nv12_size(w, h);
    if (d->frm_cap[s] < need) {
        o2n_gpu_arena_free(d->frm[s]);
        d->frm[s] = o2n_gpu_arena_alloc(0x1000, need);
        d->frm_cap[s] = d->frm[s] ? need : 0;
    }
    if (!d->frm[s]) {
        if (!(d->once & (1u << 19))) {
            d->once |= 1u << 19;
            O2N_ERR("movie: decoder %u: no memory for a %d x %d picture (slot %d)", k, w, h, s);
        }
        return false;
    }
    uint64_t t0 = now_ns();
    o2n_i420_to_nv12(frm->data[0], frm->linesize[0], frm->data[1], frm->linesize[1], frm->data[2],
                     frm->linesize[2], frm->width, frm->height, d->frm[s], w, h);
    d->cvt_ns += now_ns() - t0;
    return true;
}

/* Drains all currently ready H.264 frames from g_avc[k]. If multiple frames
   emerge (e.g. during EOS flush), earlier ones are pushed to extra output
   slots so the caller finishes the last one via o2n_mv_done(). */
static void avc_drain_ready(O2nMovieDec *d, uint32_t k, int w, int h, int64_t fallback_pts,
                            int32_t *slot_io, bool *have_io, int64_t *pts_io, uint32_t *ev_io)
{
    AVFrame *frm = g_avf[k];
    for (;;) {
        int r = avcodec_receive_frame(g_avc[k], frm);
        if (r == AVERROR(EAGAIN) || r == AVERROR_EOF) {
            break;
        }
        if (r < 0) {
            if (!(d->once & (1u << 16))) {
                d->once |= 1u << 16;
                O2N_ERR("movie: decoder %u: H.264 receive_frame error (%d; first case)", k, r);
            }
            break;
        }
        if (*have_io) {
            /* Try to queue the previous frame and claim a fresh free slot. */
            int32_t next_s = -1;
            o2n_spin_lock(&d->lk);
            for (int32_t j = 0; j < d->c.nout; j++) {
                if (!d->c.out[j].used) {
                    next_s = j;
                    break;
                }
            }
            if (next_s >= 0 && d->c.noutq < d->c.nout) {
                O2nMvOut *o = &d->c.out[*slot_io];
                o->pic = 1;
                o->pts = *pts_io;
                o->flags = 0;
                o->cli = 0;
                o->rnd = 0;
                d->c.outq[d->c.noutq++] = *slot_io;
                if (!d->c.out_signaled) {
                    d->c.out_signaled = true;
                    *ev_io |= 1u << O2N_MV_EV_OUTPUT;
                }
                d->c.out[next_s].used = 1;
                *slot_io = next_s;
                *have_io = false;
            } else {
                *have_io = false; /* overwrite current slot if all slots busy */
            }
            o2n_spin_unlock(&d->lk);
        }
        if (avc_convert_frame(d, k, frm, *slot_io, w, h)) {
            *have_io = true;
            *pts_io = frm->pts != AV_NOPTS_VALUE ? frm->pts : fallback_pts;
        }
        av_frame_unref(frm);
    }
}

static void pump_avc(O2nMovieDec *d, uint32_t k, O2nMvPacket *pk, int32_t s, int w, int h)
{
    bool eos = (pk->flags & O2N_MV_FLAG_EOS) != 0;
    bool have = false;
    int64_t out_pts = pk->pts;
    uint32_t extra_ev = 0;

    if ((pk->size > 0 || g_avc[k]) && (g_avc[k] || avc_open(d, k, w, h))) {
        uint64_t t0 = now_ns();
        uint64_t cvt0 = d->cvt_ns;
        if (pk->size > 0) {
            AVPacket *pkt = g_avp[k];
            if (av_new_packet(pkt, pk->size) == 0) {
                memcpy(pkt->data, d->in[pk->in] + pk->off, (size_t)pk->size);
                pkt->pts = pk->pts;
                pkt->dts = AV_NOPTS_VALUE;
                int sr = avcodec_send_packet(g_avc[k], pkt);
                if (sr == AVERROR(EAGAIN)) {
                    avc_drain_ready(d, k, w, h, pk->pts, &s, &have, &out_pts, &extra_ev);
                    sr = avcodec_send_packet(g_avc[k], pkt);
                }
                av_packet_unref(pkt);
                if (sr < 0 && sr != AVERROR_EOF && !(d->once & (1u << 16))) {
                    d->once |= 1u << 16;
                    O2N_ERR("movie: decoder %u: H.264 send_packet error (%d, %d bytes; first case)",
                            k, sr, pk->size);
                }
                avc_drain_ready(d, k, w, h, pk->pts, &s, &have, &out_pts, &extra_ev);
            }
        }
        if (eos) {
            avcodec_send_packet(g_avc[k], NULL);
            avc_drain_ready(d, k, w, h, pk->pts, &s, &have, &out_pts, &extra_ev);
            avcodec_flush_buffers(g_avc[k]);
        }
        uint64_t dt = (now_ns() - t0) - (d->cvt_ns - cvt0);
        d->dec_n++;
        d->dec_ns += dt;
        if (dt > d->dec_max) {
            d->dec_max = dt;
        }
        if (d->dec_n % REPORT_PACKETS == 0) {
            uint64_t dn = d->dec_n;
            O2N_INFO("movie: decoder %u: %lu packets: H.264 %lu.%02lu ms a packet (longest %lu "
                     "ms), to NV12 %lu.%02lu ms",
                     k, (unsigned long)dn, (unsigned long)(d->dec_ns / dn / 1000000),
                     (unsigned long)(d->dec_ns / dn / 10000 % 100),
                     (unsigned long)(d->dec_max / 1000000),
                     (unsigned long)(d->cvt_ns / dn / 1000000),
                     (unsigned long)(d->cvt_ns / dn / 10000 % 100));
        }
    }

    if (have) {
        pk->pts = out_pts;
    }
    o2n_spin_lock(&d->lk);
    uint32_t ev = extra_ev | o2n_mv_done(&d->c, pk, s, have);
    o2n_spin_unlock(&d->lk);
    uint64_t now = o2n_movie_now();
    if (ev & (1u << O2N_MV_EV_INPUT)) {
        o2n_movie_post(d, O2N_MV_EV_INPUT, now);
    }
    if (ev & (1u << O2N_MV_EV_OUTPUT)) {
        o2n_movie_post(d, O2N_MV_EV_OUTPUT, now);
    }
}

static bool codec_open(O2nMovieDec *d, uint32_t k, int w, int h)
{
    const char *name = d->type == MV_TYPE_VP8 ? "VP8" : "VP9";
    struct mallinfo m0 = mallinfo();
    vpx_codec_dec_cfg_t cfg = {.threads = O2N_VPX_THREADS, .w = (unsigned)w, .h = (unsigned)h};
    vpx_codec_iface_t *iface = d->type == MV_TYPE_VP8 ? vpx_codec_vp8_dx() : vpx_codec_vp9_dx();
    vpx_codec_err_t e = vpx_codec_dec_init(&g_vpx[k], iface, &cfg, 0);
    if (e) {
        O2N_ERR("movie: decoder %u: libvpx cannot make a %s decoder: %s", k, name,
                vpx_codec_err_to_string(e));
        return false;
    }
    if (d->type == MV_TYPE_VP9) {
        g_fb[k].who = "movie";
        g_fb[k].k = k;
        e = vpx_codec_set_frame_buffer_functions(&g_vpx[k], o2n_vpx_get_fb, o2n_vpx_release_fb,
                                                 &g_fb[k]);
        if (e) {
            O2N_ERR("movie: decoder %u: libvpx frame buffer callbacks: %s; its own allocation "
                    "is used",
                    k, vpx_codec_err_to_string(e));
        }
        vpx_codec_control(&g_vpx[k], VP9D_SET_ROW_MT, 1);
        vpx_codec_control(&g_vpx[k], VP9D_SET_LOOP_FILTER_OPT, 1);
    }
    g_vpx_on[k] = true;
    struct mallinfo m1 = mallinfo();
    O2N_INFO("movie: decoder %u: libvpx %s, %s decoder, %d threads; newlib heap in use %lu -> "
             "%lu KiB",
             k, vpx_codec_version_str(), name, O2N_VPX_THREADS, (unsigned long)(m0.uordblks >> 10),
             (unsigned long)(m1.uordblks >> 10));
    return true;
}

/* One packet into slot s: true when a picture came out. */
static bool decode(O2nMovieDec *d, uint32_t k, const uint8_t *p, int32_t n, int32_t s, int w,
                   int h)
{
    const char *name = d->type == MV_TYPE_VP8 ? "VP8" : "VP9";
    if (!g_vpx_on[k] && !codec_open(d, k, w, h)) {
        return false;
    }
    uint64_t t0 = now_ns();
    if (vpx_codec_decode(&g_vpx[k], p, (unsigned)n, NULL, 0)) {
        if (!(d->once & (1u << 16))) {
            d->once |= 1u << 16;
            const char *det = vpx_codec_error_detail(&g_vpx[k]);
            O2N_ERR("movie: decoder %u: %s decode error (first case, %d bytes): %s %s", k, name,
                    n, vpx_codec_error(&g_vpx[k]), det ? det : "");
        }
        return false;
    }
    vpx_codec_iter_t it = NULL;
    vpx_image_t *im, *last = NULL;
    while ((im = vpx_codec_get_frame(&g_vpx[k], &it))) {
        last = im;
    }
    uint64_t t1 = now_ns();
    d->dec_n++;
    d->dec_ns += t1 - t0;
    if (t1 - t0 > d->dec_max) {
        d->dec_max = t1 - t0;
    }
    if (!last) {
        return false; /* a hidden frame */
    }
    if (last->fmt != VPX_IMG_FMT_I420) {
        if (!(d->once & (1u << 17))) {
            d->once |= 1u << 17;
            O2N_ERR("movie: decoder %u: %s picture format 0x%x is not 8-bit 4:2:0; no picture",
                    k, name, last->fmt);
        }
        return false;
    }
    if (((int)last->d_w != w || (int)last->d_h != h) && !(d->once & (1u << 18))) {
        d->once |= 1u << 18;
        O2N_ERR("movie: decoder %u: %s picture %u x %u does not match the output %d x %d "
                "(first case): cropped / padded",
                k, name, last->d_w, last->d_h, w, h);
    }
    d->bt709 = last->cs == VPX_CS_BT_709 || (last->cs == VPX_CS_UNKNOWN && h >= 720);
    d->full = last->range == VPX_CR_FULL_RANGE;
    uint32_t need = (uint32_t)o2n_nv12_size(w, h);
    if (d->frm_cap[s] < need) {
        o2n_gpu_arena_free(d->frm[s]);
        d->frm[s] = o2n_gpu_arena_alloc(0x1000, need);
        d->frm_cap[s] = d->frm[s] ? need : 0;
    }
    if (!d->frm[s]) {
        if (!(d->once & (1u << 19))) {
            d->once |= 1u << 19;
            O2N_ERR("movie: decoder %u: no memory for a %d x %d picture (slot %d)", k, w, h, s);
        }
        return false;
    }
    o2n_i420_to_nv12(last->planes[0], last->stride[0], last->planes[1], last->stride[1],
                     last->planes[2], last->stride[2], (int)last->d_w, (int)last->d_h,
                     d->frm[s], w, h);
    uint64_t t2 = now_ns();
    d->cvt_ns += t2 - t1;
    if (d->dec_n % REPORT_PACKETS == 0) {
        uint64_t dn = d->dec_n;
        O2N_INFO("movie: decoder %u: %lu packets: libvpx %lu.%02lu ms a packet (longest %lu "
                 "ms), to NV12 %lu.%02lu ms; %u frame buffers, %lu MiB",
                 k, (unsigned long)dn, (unsigned long)(d->dec_ns / dn / 1000000),
                 (unsigned long)(d->dec_ns / dn / 10000 % 100),
                 (unsigned long)(d->dec_max / 1000000), (unsigned long)(d->cvt_ns / dn / 1000000),
                 (unsigned long)(d->cvt_ns / dn / 10000 % 100), o2n_vpx_fb_count(&g_fb[k]),
                 (unsigned long)(g_fb[k].bytes >> 20));
    }
    return true;
}

/* Takes and decodes one packet of d; false when it has none to decode. */
static bool pump_one(O2nMovieDec *d, uint32_t k)
{
    O2nMvPacket pk;
    int32_t s;
    o2n_spin_lock(&d->lk);
    bool ok = d->key && !__atomic_load_n(&d->req, __ATOMIC_ACQUIRE) && d->in[0] &&
              o2n_mv_take(&d->c, &pk, &s);
    int w = d->w > 0 ? d->w : 1920, h = d->h > 0 ? d->h : 1080;
    o2n_spin_unlock(&d->lk);
    if (!ok) {
        return false;
    }
    if (d->type == MV_TYPE_AVC) {
        pump_avc(d, k, &pk, s, w, h);
        return true;
    }
    bool got = pk.size > 0 && decode(d, k, d->in[pk.in] + pk.off, pk.size, s, w, h);
    o2n_spin_lock(&d->lk);
    uint32_t ev = o2n_mv_done(&d->c, &pk, s, got);
    o2n_spin_unlock(&d->lk);
    uint64_t now = o2n_movie_now();
    if (ev & (1u << O2N_MV_EV_INPUT)) {
        o2n_movie_post(d, O2N_MV_EV_INPUT, now);
    }
    if (ev & (1u << O2N_MV_EV_OUTPUT)) {
        o2n_movie_post(d, O2N_MV_EV_OUTPUT, now);
    }
    return true;
}

static void do_request(O2nMovieDec *d, uint32_t k, uint32_t req)
{
    if (req == MV_REQ_FLUSH || req == MV_REQ_CLOSE) {
        o2n_spin_lock(&d->lk);
        o2n_mv_reset(&d->c, o2n_movie_now(), req == MV_REQ_CLOSE);
        o2n_spin_unlock(&d->lk);
        if (req == MV_REQ_CLOSE) {
            codec_close(k);
        } else if (g_avc[k]) {
            avcodec_flush_buffers(g_avc[k]);
        }
        return;
    }
    if (req == MV_REQ_FREE) {
        codec_close(k);
        uint32_t nfb = o2n_vpx_fb_count(&g_fb[k]);
        size_t fbb = g_fb[k].bytes;
        o2n_vpx_fb_free_all(&g_fb[k]);
        size_t slots = 0;
        for (int i = 0; i < O2N_MV_NOUT; i++) {
            slots += d->frm_cap[i];
            o2n_gpu_arena_free(d->frm[i]);
            d->frm[i] = NULL;
            d->frm_cap[i] = 0;
        }
        for (int i = 0; i < O2N_MV_NIN; i++) {
            o2n_gpu_arena_free(d->in[i]); /* the destructor clears the pointers */
        }
        o2n_gpu_arena_free(d->rgba);
        d->rgba = NULL;
        d->rgba_cap = 0;
        O2N_INFO("movie: decoder %u: freed %u frame buffers (%lu MiB), %lu MiB of output slots",
                 k, nfb, (unsigned long)(fbb >> 20), (unsigned long)(slots >> 20));
        o2n_gpu_arena_trim(); /* the arena's free end goes back to the system */
    }
}

static void worker_main(void *arg)
{
    (void)arg;
    for (;;) {
        uint32_t seq = __atomic_load_n(&g_o2n_movie.work, __ATOMIC_ACQUIRE);
        bool did = false;
        /* One packet per decoder per round; requests first. */
        for (uint32_t k = 0; k < MV_MAX_DEC; k++) {
            O2nMovieDec *d = &g_o2n_movie.dec[k];
            uint32_t req = __atomic_load_n(&d->req, __ATOMIC_ACQUIRE);
            if (req) {
                do_request(d, k, req);
                __atomic_store_n(&d->req, 0, __ATOMIC_RELEASE);
                svcSignalToAddress(&d->req, SignalType_Signal, 0, -1);
                did = true;
                continue;
            }
            did |= pump_one(d, k);
        }
        if (!did) {
            svcWaitForAddress(&g_o2n_movie.work, ArbitrationType_WaitIfEqual, (s32)seq, -1);
        }
    }
}

bool o2n_movie_worker_start(void)
{
    uint8_t *scratch = malloc(O2N_YUV_SELFTEST_BYTES);
    size_t bad = scratch ? o2n_yuv_selftest(scratch) : 0;
    free(scratch);
    if (bad) {
        O2N_ERR("movie: picture conversion self-test: the fast path differs at byte %lu",
                (unsigned long)(bad - 1));
    }
    Result rc = threadCreate(&g_worker, worker_main, NULL, NULL, WORKER_STACK, WORKER_PRIO, -2);
    if (R_SUCCEEDED(rc)) {
        svcSetThreadCoreMask(g_worker.handle, -3, WORKER_CORES);
        rc = threadStart(&g_worker);
        if (R_FAILED(rc)) {
            threadClose(&g_worker);
        }
    }
    if (R_FAILED(rc)) {
        O2N_ERR("movie: decoder worker thread: 0x%x; movies cannot play", rc);
        return false;
    }
    __atomic_store_n(&g_o2n_movie.worker_up, true, __ATOMIC_RELEASE);
    O2N_INFO("movie: decoder worker up (priority 0x%x, cores 0x%x, %d libvpx threads); picture "
             "conversion self-test %s",
             WORKER_PRIO, WORKER_CORES, O2N_VPX_THREADS, bad ? "FAILED" : "ok");
    return true;
}

bool o2n_movie_start(void)
{
    return o2n_movie_worker_start();
}

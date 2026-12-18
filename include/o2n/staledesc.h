/*
 * Texture descriptors that outlive their texture's memory.
 *
 * A game may give a memory pool back while a descriptor it registered for a
 * texture in that pool is still in its texture pool. On the Switch 2 a draw
 * that samples it reads whatever the memory holds by then; here the pool's
 * GPU mapping goes with the pool, and such a draw faults. Zelda gave back the
 * pool of a scene's static shadow map and drew with its descriptor a few
 * frames later: EVT176 on the way out of the Sacred Forest Meadow (GPU page
 * fault at 0x5a9d3e000, in the pool's old range), EVT172 at a warp.
 *
 * This notes the memory pool of the texture last registered at each
 * descriptor, and when a pool goes, hands its descriptors to the caller,
 * which puts a placeholder there. Game threads call it: no locks, no
 * allocation. Portable: tested on the host.
 */
#ifndef O2N_STALEDESC_H
#define O2N_STALEDESC_H

#include <stdbool.h>
#include <stdint.h>

#define O2N_SD_IDS 65536u     /* descriptors followed in a texture pool */
#define O2N_SD_TEXPOOLS 8u    /* texture pools followed at once */
#define O2N_SD_MEMPOOLS 8192u /* memory pool slots, from 1 (O2N_NVN_MAX_POOLS) */

typedef struct {
    uint32_t state;  /* 0 free, 1 being made, 2 in use */
    uint32_t slot;   /* the memory pool it lies in, and that pool's serial */
    uint32_t serial;
    int64_t off;     /* where in it */
    uint8_t *mem;    /* its descriptors */
} O2nSdTexPool;

typedef struct {
    O2nSdTexPool tp[O2N_SD_TEXPOOLS];
    uint16_t pool[O2N_SD_IDS]; /* the memory pool of the texture at an id, 0 none */
    uint8_t at[O2N_SD_IDS];    /* the index in tp of the texture pool it was registered in */
    uint32_t top;              /* past the highest id noted */
    uint32_t has[(O2N_SD_MEMPOOLS + 32u) / 32u]; /* memory pools with a texture noted */
} O2nStaleDesc;

/* The entry of the texture pool at off in memory pool slot (serial), taken
   when new; O2N_SD_TEXPOOLS when all are in use. */
static inline uint32_t o2n_sd_texpool(O2nStaleDesc *s, uint32_t slot, uint32_t serial, int64_t off,
                                      uint8_t *mem)
{
    for (uint32_t i = 0; i < O2N_SD_TEXPOOLS; i++) {
        const O2nSdTexPool *t = &s->tp[i];
        if (__atomic_load_n(&t->state, __ATOMIC_ACQUIRE) == 2 && t->slot == slot &&
            t->serial == serial && t->off == off) {
            return i;
        }
    }
    for (uint32_t i = 0; i < O2N_SD_TEXPOOLS; i++) {
        O2nSdTexPool *t = &s->tp[i];
        uint32_t z = 0;
        if (__atomic_compare_exchange_n(&t->state, &z, 1, false, __ATOMIC_ACQUIRE,
                                        __ATOMIC_RELAXED)) {
            t->slot = slot;
            t->serial = serial;
            t->off = off;
            t->mem = mem;
            __atomic_store_n(&t->state, 2, __ATOMIC_RELEASE);
            return i;
        }
    }
    return O2N_SD_TEXPOOLS;
}

/* A texture of memory pool tex was registered at id of the texture pool at
   off in memory pool slot (serial), whose descriptors are at mem. Call it
   before the descriptor is written: o2n_sd_mem_gone then leaves it alone. */
static inline void o2n_sd_note(O2nStaleDesc *s, uint32_t slot, uint32_t serial, int64_t off,
                               uint8_t *mem, uint32_t id, uint32_t tex)
{
    if (id >= O2N_SD_IDS || tex > O2N_SD_MEMPOOLS) {
        return;
    }
    const uint32_t i = tex ? o2n_sd_texpool(s, slot, serial, off, mem) : 0;
    if (!tex || i >= O2N_SD_TEXPOOLS) {
        __atomic_store_n(&s->pool[id], 0, __ATOMIC_RELEASE);
        return;
    }
    __atomic_fetch_or(&s->has[tex / 32u], 1u << (tex % 32u), __ATOMIC_RELAXED);
    uint32_t top = __atomic_load_n(&s->top, __ATOMIC_RELAXED);
    while (top <= id && !__atomic_compare_exchange_n(&s->top, &top, id + 1, false,
                                                     __ATOMIC_RELAXED, __ATOMIC_RELAXED)) {
    }
    __atomic_store_n(&s->at[id], (uint8_t)i, __ATOMIC_RELAXED);
    __atomic_store_n(&s->pool[id], (uint16_t)tex, __ATOMIC_RELEASE);
}

static inline void o2n_sd_tp_drop(O2nStaleDesc *s, uint32_t i)
{
    const uint32_t top = __atomic_load_n(&s->top, __ATOMIC_RELAXED);
    for (uint32_t id = 0; id < top; id++) {
        if (__atomic_load_n(&s->at[id], __ATOMIC_RELAXED) == i) {
            __atomic_store_n(&s->pool[id], 0, __ATOMIC_RELAXED);
        }
    }
    __atomic_store_n(&s->tp[i].state, 0, __ATOMIC_RELEASE);
}

/* The texture pool at off in memory pool slot was finalized. */
static inline void o2n_sd_texpool_gone(O2nStaleDesc *s, uint32_t slot, int64_t off)
{
    for (uint32_t i = 0; i < O2N_SD_TEXPOOLS; i++) {
        if (__atomic_load_n(&s->tp[i].state, __ATOMIC_ACQUIRE) == 2 && s->tp[i].slot == slot &&
            s->tp[i].off == off) {
            o2n_sd_tp_drop(s, i);
        }
    }
}

/* Memory pool slot goes: the texture pools in it are forgotten (their memory
   is the game's again), and put(ctx, descriptor) is called for each
   descriptor whose texture lay in it. How many there were. */
static inline uint32_t o2n_sd_mem_gone(O2nStaleDesc *s, uint32_t slot,
                                       void (*put)(void *ctx, uint32_t tp_slot, uint8_t *desc),
                                       void *ctx)
{
    if (!slot || slot > O2N_SD_MEMPOOLS) {
        return 0;
    }
    for (uint32_t i = 0; i < O2N_SD_TEXPOOLS; i++) {
        if (__atomic_load_n(&s->tp[i].state, __ATOMIC_ACQUIRE) == 2 && s->tp[i].slot == slot) {
            o2n_sd_tp_drop(s, i);
        }
    }
    const uint32_t bit = 1u << (slot % 32u);
    if (!(__atomic_fetch_and(&s->has[slot / 32u], ~bit, __ATOMIC_ACQ_REL) & bit)) {
        return 0;
    }
    uint32_t n = 0;
    const uint32_t top = __atomic_load_n(&s->top, __ATOMIC_RELAXED);
    for (uint32_t id = 0; id < top; id++) {
        uint16_t have = (uint16_t)slot;
        if (__atomic_load_n(&s->pool[id], __ATOMIC_ACQUIRE) != have) {
            continue;
        }
        const O2nSdTexPool *t = &s->tp[__atomic_load_n(&s->at[id], __ATOMIC_RELAXED)];
        /* Only while no one registers another texture there. */
        if (__atomic_compare_exchange_n(&s->pool[id], &have, 0, false, __ATOMIC_ACQ_REL,
                                        __ATOMIC_RELAXED) &&
            __atomic_load_n(&t->state, __ATOMIC_ACQUIRE) == 2) {
            put(ctx, t->slot, t->mem + (uint64_t)id * 32u);
            n++;
        }
    }
    return n;
}

#endif

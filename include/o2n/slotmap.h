#pragma once

/*
 * Which slots of a table are taken, one bit each, so the lowest free one is
 * found by whole words. The texture table (nvn_dk.c tex_init) read its
 * entries one by one from the lowest slot that might be free. Once a texture
 * low in the table is freed and its slot taken again, the next new texture
 * reads every taken entry above it once more. A game that makes about 60
 * textures a frame over 6000 live ones and the 2048 kept after their end
 * (o2n/texkeep.h) reads tens of thousands of entries a frame, under the
 * table's lock; a search from the first entry took 3.5 ms of every frame on
 * the service thread. One thread at a time. Portable: tested on the host.
 */

#include <stdint.h>

/* The lowest free slot below n (a multiple of 64), n when all are taken. */
static inline uint32_t o2n_slotmap_first(const uint64_t *m, uint32_t n)
{
    for (uint32_t w = 0; w < n / 64u; w++) {
        if (~m[w]) {
            return w * 64u + (uint32_t)__builtin_ctzll(~m[w]);
        }
    }
    return n;
}

static inline void o2n_slotmap_take(uint64_t *m, uint32_t i)
{
    m[i / 64u] |= 1ull << (i % 64u);
}

static inline void o2n_slotmap_free(uint64_t *m, uint32_t i)
{
    m[i / 64u] &= ~(1ull << (i % 64u));
}

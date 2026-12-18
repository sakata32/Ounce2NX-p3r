#pragma once

#include <stdio.h>
#include "o2n/layout.h"
#include "o2n/rewrite.h"

typedef struct {
    uint32_t *sites;
    uint32_t count, capacity;
    O2nRewriteStats stats;
} O2nRewritePlan;

typedef struct {
    O2nRewritePlan mod[O2N_MAX_MODULES];
    uint32_t total;
} O2nRewriteCache;

/* Boot only. The arena is still in load order, before layout_finish.
 * On allocation failure retain scan statistics and use linear emission. */
bool o2n_plan_scan(O2nRewriteCache *c, const O2nArenaLayout *layout, const uint8_t *arena,
                   const O2nRewriteOptions *opt);
bool o2n_plan_read(FILE *f, O2nRewriteCache *c, const O2nArenaLayout *layout,
                   const uint8_t *arena, const O2nRewriteOptions *opt, const char build[41]);
bool o2n_plan_write(FILE *f, const O2nRewriteCache *c, const O2nArenaLayout *layout,
                    const O2nRewriteOptions *opt, const char build[41]);
void o2n_plan_free(O2nRewriteCache *c);

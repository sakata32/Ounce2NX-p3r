#pragma once

/*
 * Arena layout for the game's modules.
 *
 * Modules are placed back to back in load order (rtld, main, subsdk*, sdk),
 * each at a page-aligned offset, followed by the rewriter's patch area. This
 * matches how the system loader lays out a process's static modules, except
 * that the base is wherever the launcher maps the arena.
 */

#include <stdbool.h>
#include <stdint.h>

#include "o2n/dump.h"
#include "o2n/nso.h"

typedef struct {
    char name[12];
    O2nNsoHeader hdr;
    uint64_t offset;      /* from the arena start */
    uint64_t size;        /* image + BSS, page aligned */
    uint64_t patch_words; /* rewriter stub words scanned for this module */
    bool use_pre;         /* true: stubs go in pre-patch area below mod[0] */
} O2nModuleLayout;

typedef struct {
    O2nModuleLayout mod[O2N_MAX_MODULES];
    uint32_t count;
    uint64_t patch_offset;
    uint64_t patch_size;
    uint64_t patch_pre_src;  /* in g_b.src (after patch_offset + patch_size) */
    uint64_t patch_pre_size; /* 0 when one post-patch area reaches all modules */
    uint64_t total_size;
} O2nArenaLayout;

/* Adds a module after the previous ones. */
void o2n_layout_add(O2nArenaLayout *l, const char *name, const O2nNsoHeader *hdr);

/* Places the patch area after the last module, sized for `patch_words`
 * plus slack, and computes the total. */
void o2n_layout_finish(O2nArenaLayout *l, uint64_t patch_words);

/* Places the post-patch area after the last module and, when the modules span
 * more than an AArch64 direct branch's 128 MiB reach, adds a pre-patch area
 * mapped immediately below mod[0] for the earlier modules. */
void o2n_layout_finish_split(O2nArenaLayout *l, uint64_t hook_words, uint64_t cave_words);

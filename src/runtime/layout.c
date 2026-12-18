#include "o2n/layout.h"

#include "o2n/util.h"

void o2n_layout_add(O2nArenaLayout *l, const char *name, const O2nNsoHeader *hdr)
{
    if (l->count >= O2N_MAX_MODULES) {
        return;
    }
    uint64_t off = 0;
    if (l->count) {
        const O2nModuleLayout *p = &l->mod[l->count - 1];
        off = p->offset + p->size;
    }
    O2nModuleLayout *m = &l->mod[l->count++];
    o2n_strlcpy(m->name, name, sizeof(m->name));
    m->hdr = *hdr;
    m->offset = off;
    m->size = o2n_nso_image_size(hdr);
    m->patch_words = 0;
    m->use_pre = false;
}

void o2n_layout_finish(O2nArenaLayout *l, uint64_t patch_words)
{
    uint64_t end = 0;
    if (l->count) {
        const O2nModuleLayout *p = &l->mod[l->count - 1];
        end = p->offset + p->size;
    }
    l->patch_offset = O2N_ALIGN_UP(end, 0x1000);
    /* Slack for alignment padding the scan cannot predict exactly. */
    l->patch_size = O2N_ALIGN_UP(patch_words * 4 + 0x4000, 0x1000);
    l->patch_pre_src = 0;
    l->patch_pre_size = 0;
    l->total_size = l->patch_offset + l->patch_size;
}

void o2n_layout_finish_split(O2nArenaLayout *l, uint64_t hook_words, uint64_t cave_words)
{
    static const uint64_t k_branch_reach = 1ULL << 27; /* +-128 MiB */
    static const uint64_t k_branch_margin = 0x10000;
    uint64_t all_words = hook_words + cave_words;
    for (uint32_t m = 0; m < l->count; m++) {
        l->mod[m].use_pre = false;
        all_words += l->mod[m].patch_words;
    }
    o2n_layout_finish(l, all_words);
    if (!l->count || l->total_size < k_branch_reach - k_branch_margin) {
        return;
    }
    /* Modules span more than 128 MiB: keep later modules on the post-patch
       area and assign earlier modules (such as rtld and a large main) to a
       pre-patch area mapped directly below mod[0]. */
    uint64_t post_words = hook_words;
    uint64_t pre_words = 0;
    for (int m = (int)l->count - 1; m >= 0; m--) {
        uint64_t cand_words = post_words + l->mod[m].patch_words;
        uint64_t cand_size = O2N_ALIGN_UP(cand_words * 4 + 0x4000, 0x1000);
        uint64_t span = (l->patch_offset + cand_size) - l->mod[m].offset;
        if (span < k_branch_reach - k_branch_margin) {
            l->mod[m].use_pre = false;
            post_words = cand_words;
        } else {
            l->mod[m].use_pre = true;
            pre_words += l->mod[m].patch_words;
        }
    }
    if (pre_words) {
        pre_words += hook_words + cave_words;
    } else {
        post_words += cave_words;
    }
    l->patch_size = O2N_ALIGN_UP(post_words * 4 + 0x4000, 0x1000);
    l->patch_pre_src = l->patch_offset + l->patch_size;
    /* 64 KiB aligned so g_b.dst (= virt_base + patch_pre_size) keeps 64 KiB alignment. */
    l->patch_pre_size = pre_words ? O2N_ALIGN_UP(pre_words * 4 + 0x4000, 0x10000) : 0;
    l->total_size = l->patch_pre_src + l->patch_pre_size;
}

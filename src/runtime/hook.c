#include "o2n/hook.h"

#include "o2n/dump.h"
#include "o2n/log.h"
#include "o2n/util.h"

#define SYM_SIZE 24
#define STT_OBJECT 1
#define STT_FUNC 2

/* Open addressing only for the names requested before the boot scan. */
#define REQUESTS 512
typedef struct {
    const char *name;
    uint8_t type;
    uint64_t offset[O2N_MAX_MODULES];
} Symbol;

static Symbol catalog[REQUESTS];
static struct {
    const uint8_t *img;
    const O2nNsoHeader *header;
    uint64_t size;
} indexed[O2N_MAX_MODULES];
static unsigned modules;

void o2n_hook_catalog_reset(void)
{
    modules = 0;
    for (unsigned i = 0; i < REQUESTS; i++) {
        catalog[i].name = NULL;
    }
}

static Symbol *lookup(const char *name, uint8_t type, uint64_t bound)
{
    unsigned hash = type;
    for (uint64_t i = 0; ; i++) {
        if (i == bound || i == 1024) {
            return NULL;
        }
        if (!name[i]) {
            break;
        }
        hash = hash * 33 + (uint8_t)name[i];
    }
    for (unsigned i = 0; i < REQUESTS; i++) {
        Symbol *s = &catalog[(hash + i) % REQUESTS];
        if (!s->name || (s->type == type && !o2n_strcmp(s->name, name))) {
            return s;
        }
    }
    return NULL;
}

void o2n_hook_request(const char *name, bool object)
{
    uint8_t type = object ? STT_OBJECT : STT_FUNC;
    Symbol *s = name && !modules ? lookup(name, type, UINT64_MAX) : NULL;
    if (s && !s->name) {
        s->name = name;
        s->type = type;
    }
}

void o2n_hook_index(const uint8_t *img, uint64_t size, const O2nNsoHeader *h)
{
    uint64_t ro = h->seg[1].mem_off;
    uint64_t sym = ro + h->dynsym_off, str = ro + h->dynstr_off;
    if (modules == O2N_MAX_MODULES || sym + h->dynsym_size > size || str + h->dynstr_size > size) {
        return;
    }
    unsigned m = modules++;
    indexed[m].img = img;
    indexed[m].size = size;
    indexed[m].header = h;
    for (unsigned i = 0; i < REQUESTS; i++) {
        catalog[i].offset[m] = 0;
    }
    for (uint64_t p = sym; p + SYM_SIZE <= sym + h->dynsym_size; p += SYM_SIZE) {
        uint8_t type = img[p + 4] & 15;
        if ((type != STT_FUNC && type != STT_OBJECT) || !(img[p + 6] | img[p + 7])) {
            continue;
        }
        uint32_t off = o2n_rd32(img + p);
        if (off >= h->dynstr_size) {
            continue;
        }
        Symbol *s = lookup((const char *)img + str + off, type, h->dynstr_size - off);
        if (s && s->name && !s->offset[m]) {
            s->offset[m] = o2n_rd64(img + p + 8);
        }
    }
}

uint64_t o2n_hook_reserve_words(uint32_t n)
{
    return (uint64_t)n * O2N_HOOK_VENEER_WORDS + 2;
}

static uint64_t find_sym(const uint8_t *img, uint64_t img_size, const O2nNsoHeader *h,
                         const char *name, uint8_t type);

uint64_t o2n_hook_find(const uint8_t *img, uint64_t img_size, const O2nNsoHeader *h,
                       const char *name)
{
    return find_sym(img, img_size, h, name, STT_FUNC);
}

uint64_t o2n_hook_find_object(const uint8_t *img, uint64_t img_size, const O2nNsoHeader *h,
                              const char *name)
{
    return find_sym(img, img_size, h, name, STT_OBJECT);
}

static uint64_t find_sym(const uint8_t *img, uint64_t img_size, const O2nNsoHeader *h,
                         const char *name, uint8_t type)
{
    uint64_t ro = h->seg[1].mem_off;
    uint64_t sym = ro + h->dynsym_off, str = ro + h->dynstr_off;
    if (!h->dynsym_size || !h->dynstr_size || sym + h->dynsym_size > img_size ||
        str + h->dynstr_size > img_size) {
        return 0;
    }
    for (unsigned m = 0; m < modules; m++) {
        if (indexed[m].img == img && indexed[m].header == h && indexed[m].size == img_size) {
            Symbol *s = lookup(name, type, UINT64_MAX);
            if (s && s->name) {
                return s->offset[m];
            }
            break;
        }
    }
    size_t want = o2n_strlen(name);
    for (uint64_t p = sym; p + SYM_SIZE <= sym + h->dynsym_size; p += SYM_SIZE) {
        uint32_t st_name = o2n_rd32(img + p);
        uint8_t info = img[p + 4];
        uint16_t shndx = (uint16_t)(img[p + 6] | (img[p + 7] << 8));
        uint64_t value = o2n_rd64(img + p + 8);
        if (shndx == 0 || value == 0 || (info & 0xF) != type) {
            continue;
        }
        if ((uint64_t)st_name + want + 1 > h->dynstr_size) {
            continue;
        }
        const uint8_t *s = img + str + st_name;
        if (o2n_memcmp(s, name, want) == 0 && s[want] == 0) {
            return value;
        }
    }
    return 0;
}

uint64_t o2n_hook_setter_global(const uint8_t *img, uint64_t img_size, uint64_t mem_size,
                                const O2nNsoHeader *h, const char *name)
{
    uint64_t off = o2n_hook_find(img, img_size, h, name);
    if (!off || (off & 3) || off + 8 > h->seg[0].size || off + 8 > img_size) {
        return 0;
    }
    uint32_t a = o2n_rd32(img + off), s = o2n_rd32(img + off + 4);
    uint32_t rn = a & 31;
    /* adrp xN; strb w0, [xN, #imm12] (unsigned offset) */
    if ((a & 0x9F000000u) != 0x90000000u || (s & 0xFFC003FFu) != (0x39000000u | (rn << 5))) {
        return 0;
    }
    int64_t imm = (int64_t)(((a >> 29) & 3) | (((a >> 5) & 0x7FFFF) << 2));
    if (imm & (1LL << 20)) {
        imm -= 1LL << 21;
    }
    int64_t g = (int64_t)(off & ~0xFFFull) + imm * 4096 + (int64_t)((s >> 10) & 0xFFF);
    return g > 0 && (uint64_t)g < mem_size ? (uint64_t)g : 0;
}

bool o2n_hook_encode(uint64_t entry_addr, uint64_t veneer_addr, uint32_t index, uint64_t target,
                     uint32_t veneer[O2N_HOOK_VENEER_WORDS], uint32_t *entry_insn)
{
    if ((entry_addr & 3) || (veneer_addr & 7) || index > 0xFFFF || !target) {
        return false;
    }
    int64_t off = (int64_t)(veneer_addr - entry_addr);
    if (off < -(1LL << 27) || off >= (1LL << 27)) {
        return false;
    }
    veneer[0] = 0x52800011u | (index << 5); /* movz w17, #index */
    veneer[1] = 0x58000070u;                /* ldr x16, .+12 */
    veneer[2] = 0xD61F0200u;                /* br x16 */
    veneer[3] = 0x00000000u;                /* udf (pads the literal to 8 bytes) */
    veneer[4] = (uint32_t)target;
    veneer[5] = (uint32_t)(target >> 32);
    *entry_insn = 0x14000000u | ((uint32_t)(off >> 2) & 0x03FFFFFFu); /* b veneer */
    return true;
}

uint64_t o2n_probe_reserve_words(uint32_t n)
{
    return (uint64_t)n * O2N_PROBE_VENEER_WORDS + 2;
}

const char *o2n_probe_unmovable(uint32_t insn)
{
    if ((insn & 0x1F000000u) == 0x10000000u) {
        return "adr/adrp uses the pc";
    }
    if ((insn & 0x3B000000u) == 0x18000000u) {
        return "a literal load uses the pc";
    }
    if ((insn & 0x7C000000u) == 0x14000000u || (insn & 0x7E000000u) == 0x34000000u ||
        (insn & 0x7E000000u) == 0x36000000u || (insn & 0xFE000000u) == 0x54000000u ||
        (insn & 0xFE000000u) == 0xD6000000u) {
        return "a branch";
    }
    if ((insn & 0xFF000000u) == 0xD4000000u) {
        return "a svc or other exception";
    }
    if ((insn & 0x3F000000u) == 0x08000000u) {
        return "an exclusive load or store (the probe would clear the monitor)";
    }
    return NULL;
}

static bool branch26(uint64_t from, uint64_t to, uint32_t op, uint32_t *out)
{
    int64_t off = (int64_t)(to - from);
    if ((from & 3) || (to & 3) || off < -(1LL << 27) || off >= (1LL << 27)) {
        return false;
    }
    *out = op | ((uint32_t)(off >> 2) & 0x03FFFFFFu);
    return true;
}

bool o2n_probe_encode(uint64_t at_addr, uint32_t insn, uint64_t veneer_addr, uint32_t index,
                      uint64_t target, uint32_t veneer[O2N_PROBE_VENEER_WORDS],
                      uint32_t *at_insn)
{
    if ((veneer_addr & 7) || index > 0xFFFF || !target || o2n_probe_unmovable(insn)) {
        return false;
    }
    uint32_t back, to;
    if (!branch26(veneer_addr + 32, at_addr + 4, 0x14000000u, &back) ||
        !branch26(at_addr, veneer_addr, 0x14000000u, &to)) {
        return false;
    }
    veneer[0] = 0xA9BE47F0u;                 /* stp x16, x17, [sp, #-32]! */
    veneer[1] = 0xF9000BFEu;                 /* str x30, [sp, #16] */
    veneer[2] = 0x52800011u | (index << 5);  /* movz w17, #index */
    veneer[3] = 0x58000000u | (7u << 5) | 16; /* ldr x16, .+28 (word 10) */
    veneer[4] = 0xD63F0200u;                 /* blr x16 */
    veneer[5] = 0xF9400BFEu;                 /* ldr x30, [sp, #16] */
    veneer[6] = 0xA8C247F0u;                 /* ldp x16, x17, [sp], #32 */
    veneer[7] = insn;
    veneer[8] = back;
    veneer[9] = 0x00000000u; /* udf (pads the literal to 8 bytes) */
    veneer[10] = (uint32_t)target;
    veneer[11] = (uint32_t)(target >> 32);
    *at_insn = to;
    return true;
}

bool o2n_hook_install_probe_at(uint8_t *img, uint64_t text_size, uint64_t img_addr,
                               O2nRewriteTarget *t, uint64_t off, uint32_t index,
                               uint64_t target, char *err, size_t errsz)
{
    if (off >= text_size || (off & 3)) {
        o2n_snprintf(err, errsz, "+0x%lx is not in text", (unsigned long)off);
        return false;
    }
    uint32_t insn = o2n_rd32(img + off);
    const char *why = o2n_probe_unmovable(insn);
    if (why) {
        o2n_snprintf(err, errsz, "the instruction there (0x%08x) cannot move: %s", insn, why);
        return false;
    }
    t->patch_used = O2N_ALIGN_UP(t->patch_used, 2);
    if (t->patch_used + O2N_PROBE_VENEER_WORDS > t->patch_cap) {
        o2n_snprintf(err, errsz, "patch area full");
        return false;
    }
    uint64_t veneer_addr = t->patch_addr + t->patch_used * 4;
    uint32_t at;
    if (!o2n_probe_encode(img_addr + off, insn, veneer_addr, index, target,
                          t->patch + t->patch_used, &at)) {
        o2n_snprintf(err, errsz, "veneer out of branch range");
        return false;
    }
    t->patch_used += O2N_PROBE_VENEER_WORDS;
    o2n_wr32(img + off, at);
    return true;
}

bool o2n_hook_install_at(uint8_t *img, uint64_t text_size, uint64_t img_addr, O2nRewriteTarget *t,
                         uint64_t off, uint32_t index, uint64_t target, char *err, size_t errsz)
{
    if (off >= text_size || (off & 3)) {
        o2n_snprintf(err, errsz, "+0x%lx is not in text", (unsigned long)off);
        return false;
    }
    t->patch_used = O2N_ALIGN_UP(t->patch_used, 2);
    if (t->patch_used + O2N_HOOK_VENEER_WORDS > t->patch_cap) {
        o2n_snprintf(err, errsz, "patch area full");
        return false;
    }
    uint64_t veneer_addr = t->patch_addr + t->patch_used * 4;
    uint32_t insn;
    if (!o2n_hook_encode(img_addr + off, veneer_addr, index, target, t->patch + t->patch_used,
                         &insn)) {
        o2n_snprintf(err, errsz, "veneer out of branch range");
        return false;
    }
    t->patch_used += O2N_HOOK_VENEER_WORDS;
    o2n_wr32(img + off, insn);
    return true;
}

uint64_t o2n_hook_wrap_reserve_words(uint32_t n)
{
    return (uint64_t)n * O2N_HOOK_WRAP_WORDS + 2;
}

bool o2n_hook_install_wrap_at(uint8_t *img, uint64_t text_size, uint64_t img_addr,
                              O2nRewriteTarget *t, uint64_t off, uint64_t target, uint64_t *body,
                              char *err, size_t errsz)
{
    if (off >= text_size || (off & 3)) {
        o2n_snprintf(err, errsz, "+0x%lx is not in text", (unsigned long)off);
        return false;
    }
    uint32_t insn = o2n_rd32(img + off), back;
    const char *why = o2n_probe_unmovable(insn);
    if (why) {
        o2n_snprintf(err, errsz, "the instruction there (0x%08x) cannot move: %s", insn, why);
        return false;
    }
    uint64_t used = O2N_ALIGN_UP(t->patch_used, 2);
    if (used + O2N_HOOK_WRAP_WORDS > t->patch_cap) {
        o2n_snprintf(err, errsz, "patch area full");
        return false;
    }
    uint64_t moved = t->patch_addr + (used + O2N_HOOK_VENEER_WORDS) * 4;
    if (!branch26(moved + 4, img_addr + off + 4, 0x14000000u, &back)) {
        o2n_snprintf(err, errsz, "veneer out of branch range");
        return false;
    }
    if (!o2n_hook_install_at(img, text_size, img_addr, t, off, 0, target, err, errsz)) {
        return false;
    }
    t->patch[t->patch_used++] = insn;
    t->patch[t->patch_used++] = back;
    *body = moved;
    return true;
}

int o2n_hook_install(uint8_t *img, uint64_t img_size, const O2nNsoHeader *h, uint64_t img_addr,
                     O2nRewriteTarget *t, const O2nHookDef *defs, uint32_t n, bool *installed,
                     char *err, size_t errsz)
{
    int count = 0;
    for (uint32_t i = 0; i < n; i++) {
        if (installed[i]) {
            continue;
        }
        uint64_t off = o2n_hook_find(img, img_size, h, defs[i].name);
        if (!off) {
            continue;
        }
        char why[96];
        if (!o2n_hook_install_at(img, h->seg[0].size, img_addr, t, off, i, defs[i].target, why,
                                 sizeof(why))) {
            o2n_snprintf(err, errsz, "hook %s: %s", defs[i].name, why);
            return -1;
        }
        installed[i] = true;
        count++;
        O2N_DEBUG("hook %s at +0x%lx", defs[i].name, (unsigned long)off);
    }
    return count;
}

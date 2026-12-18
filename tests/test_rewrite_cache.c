#include "o2n/codec.h"
/* Link with runtime/{rewrite,rewrite_cache}.c and common/{codec,util}.c. */
#include "o2n/rewrite_cache.h"

#include <assert.h>
#include <string.h>

static const uint32_t sample[] = {
    0xd503201f, 0xd65f0bff, 0xdac10000, 0xf8bfc000, 0xf8200022,
    0xd4000421, 0xd53be020, 0xd65f0fff, 0xd4000001, 0xd50330ff,
    0xc8a17c43 /* cas x1, x3, [x2]: exercises st->cas + opt->spin_entry */
};
#define SAMPLE_WORDS (sizeof(sample) / sizeof(*sample))
static uint32_t arena[4][SAMPLE_WORDS];
static O2nArenaLayout layout;
static O2nRewriteCache scan, hit;
static O2nRewriteOptions opt = {true, 0x1234, 0, 0};
static char build[] = "0123456789abcdef0123456789abcdef01234567";

static FILE *encode(void)
{
    FILE *f = tmpfile();
    assert(f && o2n_plan_write(f, &scan, &layout, &opt, build));
    return f;
}

static bool read_plan(FILE *f)
{
    rewind(f);
    return o2n_plan_read(f, &hit, &layout, (const uint8_t *)arena, &opt, build);
}

static void parity(unsigned m)
{
    uint32_t a[SAMPLE_WORDS], b[SAMPLE_WORDS], x[256] = {0}, y[256] = {0};
    memcpy(a, arena[m], sizeof(a));
    memcpy(b, a, sizeof(b));
    O2nRewriteTarget full = {a, SAMPLE_WORDS, 0x800000, x, 256, 1, 0x810000};
    O2nRewriteTarget fast = {b, SAMPLE_WORDS, 0x800000, y, 256, 1, 0x810000};
    O2nRewriteStats st;
    char err[160];
    O2nRewritePlan *p = &hit.mod[m];
    assert(!memcmp(&p->stats, &scan.mod[m].stats, sizeof(st)));
    size_t n = 0;
    for (unsigned k = 0; k < SAMPLE_WORDS; k++) {
        int kind = o2n_rewrite_classify(a[k], &opt);
        if (kind >= 0) {
            assert(n < p->count);
            assert(p->sites[n++] == (((uint32_t)kind << O2N_SITE_SHIFT) | k));
        }
    }
    assert(n == p->count);
    assert(!o2n_rewrite_apply(&full, &opt, &st, err, sizeof(err)));
    assert(!o2n_rewrite_planned(&fast, &opt, &p->stats, p->sites, n, err, sizeof(err)));
    assert(!memcmp(a, b, sizeof(a)) && !memcmp(x, y, sizeof(x)));
    assert(full.patch_used == fast.patch_used && !memcmp(&st, &p->stats, sizeof(st)));
}

int main(void)
{
    const char *names[] = {"rtld", "main", "subsdk0", "sdk"};
    layout.count = 4;
    for (unsigned m = 0; m < 4; m++) {
        O2nModuleLayout *ml = &layout.mod[m];
        strcpy(ml->name, names[m]);
        ml->offset = m * sizeof(sample);
        ml->hdr.module_id[31] = m;
        ml->hdr.seg[0].size = sizeof(sample);
        ml->hdr.seg[0].hashed = ml->hdr.seg[1].hashed = true;
        if (m) {
            memcpy(arena[m], sample, sizeof(sample));
        }
        o2n_sha256(arena[m], sizeof(sample), ml->hdr.seg[0].hash);
    }
    assert(o2n_plan_scan(&scan, &layout, (const uint8_t *)arena, &opt));
    assert(scan.total == 30);
    assert(scan.mod[1].stats.cas == 1);
    FILE *f = encode();
    opt.gate_entry += 4096;
    assert(read_plan(f) && hit.total == scan.total);
    for (unsigned m = 0; m < 4; m++) {
        parity(m);
    }
    /* Re-verify parity with spin_entry enabled (v0.1.6 spin_sleep counter). */
    opt.spin_entry = 0x56780;
    assert(o2n_plan_scan(&scan, &layout, (const uint8_t *)arena, &opt));
    assert(read_plan(f) && hit.total == scan.total);
    for (unsigned m = 0; m < 4; m++) {
        parity(m);
    }
    opt.spin_entry = 0;
    assert(o2n_plan_scan(&scan, &layout, (const uint8_t *)arena, &opt));
#define REJECT(field) do { (field) ^= 1; assert(!read_plan(f)); (field) ^= 1; } while (0)
    O2nNsoHeader *h = &layout.mod[3].hdr;
    REJECT(h->module_id[31]);
    REJECT(h->seg[0].hash[31]);
    REJECT(h->seg[1].hash[0]);
    REJECT(h->seg[0].file_off);
    REJECT(h->seg[0].size);
    REJECT(h->seg[1].hashed);
    REJECT(build[39]);
    REJECT(opt.scale_ticks);
    REJECT(layout.count);
    REJECT(arena[3][1]);
    assert(!hit.total && !hit.mod[1].sites);
    rewind(f);
    unsigned char buf[4096];
    size_t len = fread(buf, 1, sizeof(buf), f);
    fclose(f);
    for (size_t i = 0; i < 5; i++) {
        size_t at[] = {0, 44, len - 33, len - 1, len};
        f = tmpfile();
        assert(f && fwrite(buf, 1, len, f) == len);
        assert(!fseek(f, (long)at[i], SEEK_SET));
        fputc(at[i] == len ? 0 : buf[at[i]] ^ 1, f);
        assert(!read_plan(f));
        fclose(f);
    }
    f = tmpfile();
    assert(f && fwrite(buf, 1, len - 1, f) == len - 1 && !read_plan(f));
    fclose(f);

    /* Re-encode with valid digests to exercise structural checks. */
    uint32_t *sites = scan.mod[1].sites;
    uint32_t saved = sites[0];
    uint32_t bad[] = {SAMPLE_WORDS, 0xf0000001, sites[1], 0, 0x10000001};
    for (unsigned i = 0; i < sizeof(bad) / sizeof(*bad); i++) {
        sites[0] = bad[i];
        f = encode();
        assert(!read_plan(f));
        fclose(f);
    }
    sites[0] = saved;
    scan.mod[1].stats.sites[0]++;
    f = encode();
    assert(!read_plan(f));
    fclose(f);
    arena[2][0] = 0xd69f0bff;
    assert(!o2n_plan_scan(&scan, &layout, (const uint8_t *)arena, &opt));
    assert(scan.mod[2].stats.unsupported == 1);
    o2n_plan_free(&scan);
    o2n_plan_free(&hit);
    puts("rewrite cache passed");
    return 0;
}

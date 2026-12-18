#define _GNU_SOURCE
/* Link with src/common/{config,util,patch,peek,upscale,pgate,gsfold,dither,bisect,log}.c. */
#include "o2n/config.h"

#include <assert.h>
#include <stdio.h>
#include <stdlib.h>
#include <string.h>
#include <unistd.h>

static void load_text(O2nGameInfo *gi, const char *text)
{
    char path[] = "/tmp/o2n_tiled_cache_test_XXXXXX";
    int fd = mkstemp(path);
    assert(fd >= 0);
    FILE *f = fdopen(fd, "wb");
    assert(f);
    assert(fwrite(text, 1, strlen(text), f) == strlen(text));
    assert(fclose(f) == 0);
    assert(o2n_game_info_load(gi, path));
    remove(path);
}

int main(void)
{
    O2nGameInfo gi;

    /* Default (omitted): off. */
    load_text(&gi, "title_id = 0x0100000000001000\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_OFF);
    assert(gi.tiled_cache_bad_line == 0);

    /* Explicit modes. */
    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = off\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_OFF);
    assert(gi.tiled_cache_bad_line == 0);

    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = on\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_ON);
    assert(gi.tiled_cache_bad_line == 0);

    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = alternate\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_ALTERNATE);
    assert(gi.tiled_cache_bad_line == 0);

    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = mrt\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_MRT);
    assert(gi.tiled_cache_bad_line == 0);

    /* Boolean/numeric aliases. */
    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = 1\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_ON);
    assert(gi.tiled_cache_bad_line == 0);

    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = true\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_ON);
    assert(gi.tiled_cache_bad_line == 0);

    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = mrt\ngpu_tiled_cache = 0\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_OFF);
    assert(gi.tiled_cache_bad_line == 0);

    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = on\ngpu_tiled_cache = false\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_OFF);
    assert(gi.tiled_cache_bad_line == 0);

    /* Last valid setting wins. */
    load_text(&gi, "title_id = 0x0100000000001000\ngpu_tiled_cache = on\ngpu_tiled_cache = mrt\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_MRT);
    assert(gi.tiled_cache_bad_line == 0);

    /* Invalid value records 1-based line number. */
    load_text(&gi, "title_id = 0x0100000000001000\n# comment\ngpu_tiled_cache = bogus\n");
    assert(gi.tiled_cache == O2N_TILED_CACHE_OFF);
    assert(gi.tiled_cache_bad_line == 3);

    puts("gpu_tiled_cache config passed");
    return 0;
}

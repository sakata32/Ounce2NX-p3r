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
    char path[] = "/tmp/o2n_cpu_boost_test_XXXXXX";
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

    /* Default (omitted): fastload (cpu_boost_off == false). */
    load_text(&gi, "title_id = 0x0100000000001000\n");
    assert(!gi.cpu_boost_off);
    assert(gi.cpu_boost_bad_line == 0);

    /* Explicit off. */
    load_text(&gi, "title_id = 0x0100000000001000\ncpu_boost_mode = off\n");
    assert(gi.cpu_boost_off);
    assert(gi.cpu_boost_bad_line == 0);

    /* Explicit fastload overrides earlier off. */
    load_text(&gi, "title_id = 0x0100000000001000\ncpu_boost_mode = off\ncpu_boost_mode = fastload\n");
    assert(!gi.cpu_boost_off);
    assert(gi.cpu_boost_bad_line == 0);

    /* Invalid value records 1-based line number. */
    load_text(&gi, "title_id = 0x0100000000001000\n# comment\ncpu_boost_mode = turbo\n");
    assert(!gi.cpu_boost_off);
    assert(gi.cpu_boost_bad_line == 3);

    puts("cpu_boost_mode config passed");
    return 0;
}

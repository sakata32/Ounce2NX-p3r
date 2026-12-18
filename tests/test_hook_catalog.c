#include "o2n/hook.h"
#include <assert.h>
#include <stdio.h>
#include <string.h>

static void symbol(uint8_t *p, unsigned name, unsigned type, unsigned off)
{
    p[0] = name;
    p[4] = type;
    p[6] = 1;
    p[8] = off;
}

int main(void)
{
    uint8_t img[256] = {0}, other[256];
    O2nNsoHeader h = {.dynsym_size = 144, .dynstr_off = 160, .dynstr_size = 14};
    memcpy(img + 160, "fun\0extra\0bad!", 14);
    symbol(img, 0, 2, 0);
    symbol(img + 24, 0, 1, 12);
    symbol(img + 48, 0, 2, 20);
    symbol(img + 72, 0, 2, 28);
    symbol(img + 96, 4, 2, 36);
    symbol(img + 120, 10, 2, 44);
    memcpy(other, img, sizeof(img));
    other[56] = 60;
    o2n_hook_catalog_reset();
    o2n_hook_request("fun", true);
    o2n_hook_request("fun", false);
    o2n_hook_request("absent", false);
    o2n_hook_request("bad!", false);
    o2n_hook_index(img, sizeof(img), &h);
    o2n_hook_index(other, sizeof(other), &h);
    assert(o2n_hook_find(img, sizeof(img), &h, "fun") == 20);
    assert(o2n_hook_find_object(img, sizeof(img), &h, "fun") == 12);
    assert(o2n_hook_find(other, sizeof(other), &h, "fun") == 60);
    assert(o2n_hook_find(img, sizeof(img), &h, "extra") == 36);
    assert(!o2n_hook_find(img, sizeof(img), &h, "bad!"));
    memcpy(img + 164, "absent", 7);
    assert(!o2n_hook_find(img, sizeof(img), &h, "absent"));
    o2n_hook_catalog_reset();
    assert(o2n_hook_find(img, sizeof(img), &h, "absent") == 36);
    puts("hook catalog passed");
    return 0;
}

// Bound both GPU timing polls. x25 holds the start tick of this pair.
// Leave the distant sleep calls in main. Replay each barrier before polling.
//! base = 0x40
//! patch = main+0x40185d4 0xd5033bbf b:{first} First GPU timing pair
//! patch = main+0x4018688 0xd5033bbf b:{later} Later GPU timing pairs
first:
    bl main_56342b0
    sub x8, x0, x25
    lsr x8, x8, #25
    cbnz x8, discard
    dmb ish
    b main_40185d8
later:
    bl main_56342b0
    sub x8, x0, x25
    lsr x8, x8, #25
    cbnz x8, partial
    dmb ish
    b main_401868c
partial:
    // Restore the output pointers and ring index spilled after pair zero.
    ldp x27, x26, [sp, #8]
    ldp x23, x22, [sp, #0x18]
    str wzr, [x24, #8]
discard:
    // Enter the empty-list path with the owner and valid bit restored.
    ldur x19, [x29, #-0x18]
    mov w8, wzr
    b main_4018704

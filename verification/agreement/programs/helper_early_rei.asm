; DR-0005 method 1, handler helper returning with an early REI (its twin,
; returning with RET, is helper_ret.asm; only 0x730 differs).
        CALL 0x010          ; bootstrap: puts 0x002 on the stack
        NOP                 ; 0x002
        STC                 ; 0x003
        JC   0x020          ; 0x004
        .org 0x010
        REI                 ; bootstrap return
        .org 0x710
        CALL 0x730          ; outer handler, vector 0x10
        CLC
        REI
        .org 0x720
        REI                 ; second handler, vector 0x20
        .org 0x730
        REI                 ; the helper's early return

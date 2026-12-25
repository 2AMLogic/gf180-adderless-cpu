; DR-0005 method 1, halt versus IRQ: the byte at 0x003 is patched to a
; reserved opcode (F8) for the fault run.  With the byte left as the NOP
; it is here, the same image is the legal counterpart (that run is
; legal_nop_counterpart.asm's, so each program keeps one image).
        CALL 0x010
        NOP
        NOP                 ; 0x002, E1
        NOP                 ; 0x003, E2: the fault edge, or the legal NOP
        NOP
        .org 0x010
        REI

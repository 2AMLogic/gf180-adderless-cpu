; DR-0005 method 1, the wrapping CALL image.  The byte E3 at 0x000 is both
; the reset NOP and the low byte of CALL 0x3E3 (a two-byte fetch across wrap).
        NOP                 ; 0x000: E3
        LDA  A,#0
        JMP  0x7FF
        .org 0x3E3
        RET
        .org 0x7FF
        CALL 0x3E3          ; F3 at 0x7FF, E3 at 0x000 again

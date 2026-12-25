; The DR-0002 stack cases and DR-0007's: nine pushes overflow entry 0,
; eight pops unwind, the ninth finds the stack empty, and the index stays
; where it was, so the next push fills physical entry 1.
        CALL l1             ; 0x000: entry 0 = 0x002; the ninth push
                            ; overwrites it
        .org 0x010
l1:     CALL 0x020          ; entry 1 = 0x012
        .org 0x012
        RET
        .org 0x020
        CALL 0x030          ; entry 2 = 0x022
        .org 0x022
        RET
        .org 0x030
        CALL 0x040
        .org 0x032
        RET
        .org 0x040
        CALL 0x050
        .org 0x042
        RET
        .org 0x050
        CALL 0x060
        .org 0x052
        RET
        .org 0x060
        CALL 0x070
        .org 0x062
        RET
        .org 0x070
        CALL 0x080
        .org 0x072
        RET
        .org 0x080
        CALL 0x090          ; the ninth push: entry 0 again, 0x002 lost
        .org 0x082
        RET
        .org 0x090
        RET

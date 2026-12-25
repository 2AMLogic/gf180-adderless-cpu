; Interrupt between CMP and its branch (DR-0005): the handler changes Z
; and C, and REI restores the branch decision.
        CALL init           ; 0x000: entry 0 = 0x002
        LDA  A,#1           ; 0x002
        MOV  R0,#2          ; 0x004
        CMP  A,R0           ; 0x006: Z=0, C=1.  The request is accepted here.
        JC   taken          ; 0x007: taken with C=1 restored
        JMP  wrong
        .org 0x020
init:   REI
        .org 0x030
taken:  JZ   wrong          ; Z=0 restored: not taken
        LDA  A,#0x5C
        JMP  done
        .org 0x040
wrong:  LDA  A,#0xEE
done:   JMP  done
        .org 0x700          ; vector 0x00
        LDA  A,#0           ; Z=1
        CLC                 ; C=0
        REI

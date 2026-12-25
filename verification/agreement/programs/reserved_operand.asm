; Reserved values as data (DR-0005): each of the fifty as an
; immediate, and three as the low byte of a jump or call target.
; None of them is fetched as an opcode, so nothing halts.
        LDA  A,#0xA8
        MOV  R0,#0xA9
        LDA  A,#0xAA
        MOV  R1,#0xAB
        LDA  A,#0xAC
        MOV  R2,#0xAD
        LDA  A,#0xAE
        MOV  R3,#0xAF
        LDA  A,#0xB0
        MOV  R4,#0xB1
        LDA  A,#0xB2
        MOV  R5,#0xB3
        LDA  A,#0xB4
        MOV  R6,#0xB5
        LDA  A,#0xB6
        MOV  R0,#0xB7
        LDA  A,#0xB8
        MOV  R1,#0xB9
        LDA  A,#0xBA
        MOV  R2,#0xBB
        LDA  A,#0xBC
        MOV  R3,#0xBD
        LDA  A,#0xBE
        MOV  R4,#0xBF
        LDA  A,#0xC1
        MOV  R5,#0xC3
        LDA  A,#0xC5
        MOV  R6,#0xC7
        LDA  A,#0xC9
        MOV  R0,#0xCB
        LDA  A,#0xCD
        MOV  R1,#0xCF
        LDA  A,#0xE6
        MOV  R2,#0xE7
        LDA  A,#0xE8
        MOV  R3,#0xE9
        LDA  A,#0xEA
        MOV  R4,#0xEB
        LDA  A,#0xEC
        MOV  R5,#0xED
        LDA  A,#0xEE
        MOV  R6,#0xEF
        LDA  A,#0xF8
        MOV  R0,#0xF9
        LDA  A,#0xFA
        MOV  R1,#0xFB
        LDA  A,#0xFC
        MOV  R2,#0xFD
        LDA  A,#0xFE
        MOV  R3,#0xFF
        STC                 ; C=1, so the JC below is taken
        JMP  0x1F8          ; F8 as the target's low byte
        .org 0x0C0
        JMP  end            ; where the JMP at 0x3FF lands (operand at 0x000)
        .org 0x100
        CALL 0x2C1          ; C1 as the target's low byte
        RET                 ; entry 1 is gone; back to 0x1FA
        .org 0x1F8
        CALL 0x100
        JMP  0x3FF
        .org 0x200
end:    JMP  end
        .org 0x2C1
        JC   0x3E6          ; E6 as the target's low byte, taken
        .org 0x3E6
        RET                 ; pops entry 1 (0x102)
        .org 0x3FF
        JMP  0x0C0          ; opcode at 0x3FF, operand C0 at 0x000

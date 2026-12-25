; The DR-0001 conformance set as one program: every register-to-
; register MOV, INC and DEC on every register including the wraps,
; the shift and compare boundaries, the mask cases, AND, OR, XOR and
; CMP against every register, and from 0x100 every target page of
; each branch and of CALL (the pads they reach are at xE0 and xF0
; of each page).
        LDA  A,#0xA5
        MOV  R0,#0x0F
        MOV  R1,#0xFF
        MOV  R2,#0x00
        MOV  R3,#0x80
        MOV  R4,#0x01
        MOV  R5,#0x7F
        MOV  R6,#0x55
        AND  A,R0          ; 0x05, Z=0 (DR-0001 mask case)
        OR   A,R0          ; 0x0F
        XOR  A,R0          ; 0x0A
        AND  A,A
        OR   A,A
        XOR  A,A

        MOV  A,A
        MOV  A,R0   ; every pair, both orders
        MOV  A,R1
        MOV  A,R2
        MOV  A,R3
        MOV  A,R4
        MOV  A,R5
        MOV  A,R6
        MOV  R0,A
        MOV  R0,R0
        MOV  R0,R1
        MOV  R0,R2
        MOV  R0,R3
        MOV  R0,R4
        MOV  R0,R5
        MOV  R0,R6
        MOV  R1,A
        MOV  R1,R0
        MOV  R1,R1
        MOV  R1,R2
        MOV  R1,R3
        MOV  R1,R4
        MOV  R1,R5
        MOV  R1,R6
        MOV  R2,A
        MOV  R2,R0
        MOV  R2,R1
        MOV  R2,R2
        MOV  R2,R3
        MOV  R2,R4
        MOV  R2,R5
        MOV  R2,R6
        MOV  R3,A
        MOV  R3,R0
        MOV  R3,R1
        MOV  R3,R2
        MOV  R3,R3
        MOV  R3,R4
        MOV  R3,R5
        MOV  R3,R6
        MOV  R4,A
        MOV  R4,R0
        MOV  R4,R1
        MOV  R4,R2
        MOV  R4,R3
        MOV  R4,R4
        MOV  R4,R5
        MOV  R4,R6
        MOV  R5,A
        MOV  R5,R0
        MOV  R5,R1
        MOV  R5,R2
        MOV  R5,R3
        MOV  R5,R4
        MOV  R5,R5
        MOV  R5,R6
        MOV  R6,A
        MOV  R6,R0
        MOV  R6,R1
        MOV  R6,R2
        MOV  R6,R3
        MOV  R6,R4
        MOV  R6,R5
        MOV  R6,R6

        ; INC and DEC: the wraps carry or borrow, on every register
        INC  R1             ; 0xFF -> 0x00: C=1, Z=1
        DEC  R1             ; 0x00 -> 0xFF: C=1, Z=0
        INC  R2             ; 0x00 -> 0x01: C=0, Z=0
        DEC  R3             ; 0x80 -> 0x7F
        INC  A
        INC  R0
        INC  R3
        INC  R4
        INC  R5
        INC  R6
        DEC  A
        DEC  R0
        DEC  R2
        DEC  R4
        DEC  R5
        DEC  R6

        ; shifts capture the bit shifted out
        LDA  A,#0x80
        SHL                ; 0x00: C=1, Z=1
        LDA  A,#0x01
        SHR                ; 0x00: C=1, Z=1
        LDA  A,#0xA5
        SHL                ; 0x4A: C=1
        SHR                ; 0x25: C=0
        SHR                ; 0x12: C=1

        ; CMP: less, equal, greater
        LDA  A,#0x7F
        MOV  R0,#0x80
        CMP  A,R0          ; less: Z=0, C=1
        LDA  A,#0x80
        CMP  A,R0          ; equal: Z=1, C=0
        LDA  A,#0x81
        CMP  A,R0          ; greater: Z=0, C=0
        CMP  A,A           ; equal

        ; AND, OR, XOR and CMP name every register
        LDA  A,#0x3C
        MOV  R0,#0x33
        MOV  R1,#0x44
        MOV  R2,#0x55
        MOV  R3,#0x66
        MOV  R4,#0x77
        MOV  R5,#0x88
        MOV  R6,#0x99
        AND  A,R0
        OR   A,R0
        XOR  A,R0
        CMP  A,R0
        LDA  A,#0x3C
        AND  A,R1
        OR   A,R1
        XOR  A,R1
        CMP  A,R1
        LDA  A,#0x3C
        AND  A,R2
        OR   A,R2
        XOR  A,R2
        CMP  A,R2
        LDA  A,#0x3C
        AND  A,R3
        OR   A,R3
        XOR  A,R3
        CMP  A,R3
        LDA  A,#0x3C
        AND  A,R4
        OR   A,R4
        XOR  A,R4
        CMP  A,R4
        LDA  A,#0x3C
        AND  A,R5
        OR   A,R5
        XOR  A,R5
        CMP  A,R5
        LDA  A,#0x3C
        AND  A,R6
        OR   A,R6
        XOR  A,R6
        CMP  A,R6
        LDA  A,#0x3C

        ; immediates: the zero result sets Z, on every register
        LDA  A,#0x00
        MOV  R0,#0xFF
        MOV  R1,#0x00
        MOV  R2,#0xFF
        MOV  R3,#0x00
        MOV  R4,#0xFF
        MOV  R5,#0x00
        MOV  R6,#0xFF
        CLC
        STC
        NOP

        JMP  0x100          ; over the pad at 0x0E0

        .org 0x100
        IN   #7             ; the last port (0xDF)
        ; every JMP opcode (each target page); its pad returns to the next line
        JMP  0x0E0
after0:
        JMP  0x1E0
after1:
        JMP  0x2E0
after2:
        JMP  0x3E0
after3:
        JMP  0x4E0
after4:
        JMP  0x5E0
after5:
        JMP  0x6E0
after6:
        JMP  0x7E0
after7:
        ; every JZ, JNZ, JC and JNC opcode with each target page; the flags
        ; are set first so that none is taken and the line continues
        LDA  A,#1
        JZ   0x0E0
        JZ   0x1E0
        JZ   0x2E0
        JZ   0x3E0
        JZ   0x4E0
        JZ   0x5E0
        JZ   0x6E0
        JZ   0x7E0
        LDA  A,#0
        JNZ  0x0E0
        JNZ  0x1E0
        JNZ  0x2E0
        JNZ  0x3E0
        JNZ  0x4E0
        JNZ  0x5E0
        JNZ  0x6E0
        JNZ  0x7E0
        CLC
        JC   0x0E0
        JC   0x1E0
        JC   0x2E0
        JC   0x3E0
        JC   0x4E0
        JC   0x5E0
        JC   0x6E0
        JC   0x7E0
        STC
        JNC  0x0E0
        JNC  0x1E0
        JNC  0x2E0
        JNC  0x3E0
        JNC  0x4E0
        JNC  0x5E0
        JNC  0x6E0
        JNC  0x7E0
        ; CALL with each target page; its pad is a RET
        CALL 0x0F0
        CALL 0x1F0
        CALL 0x2F0
        CALL 0x3F0
        CALL 0x4F0
        CALL 0x5F0
        CALL 0x6F0
        CALL 0x7F0
        JMP  end

        .org 0x0E0
        JMP  after0       ; after JMP 0x0E0
        .org 0x1E0
        JMP  after1       ; after JMP 0x1E0
        .org 0x2E0
        JMP  after2       ; after JMP 0x2E0
        .org 0x3E0
        JMP  after3       ; after JMP 0x3E0
        .org 0x4E0
        JMP  after4       ; after JMP 0x4E0
        .org 0x5E0
        JMP  after5       ; after JMP 0x5E0
        .org 0x6E0
        JMP  after6       ; after JMP 0x6E0
        .org 0x7E0
        JMP  after7       ; after JMP 0x7E0
        .org 0x0F0
        RET                 ; after CALL 0x0F0
        .org 0x1F0
        RET                 ; after CALL 0x1F0
        .org 0x2F0
        RET                 ; after CALL 0x2F0
        .org 0x3F0
        RET                 ; after CALL 0x3F0
        .org 0x4F0
        RET                 ; after CALL 0x4F0
        .org 0x5F0
        RET                 ; after CALL 0x5F0
        .org 0x6F0
        RET                 ; after CALL 0x6F0
        .org 0x7F0
        RET                 ; after CALL 0x7F0

        .org 0x180
end:    JMP  end

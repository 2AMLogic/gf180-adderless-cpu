; All seven ADD encodings in turn, each with a value that carries into
; the next bit, the addend unchanged.
        LDA  A,#0x01
        MOV  R0,#0x01
        MOV  R1,#0x02
        MOV  R2,#0x04
        MOV  R3,#0x08
        MOV  R4,#0x10
        MOV  R5,#0x20
        MOV  R6,#0x40
        ADD  A,R0          ; 0x02
        ADD  A,R1          ; 0x04
        ADD  A,R2          ; 0x08
        ADD  A,R3          ; 0x10
        ADD  A,R4          ; 0x20
        ADD  A,R5          ; 0x40
        ADD  A,R6          ; 0x80, C=0, Z=0
        MOV  R0,A
        ADD  A,R0          ; 0x00, C=1, Z=1 (0x80 + 0x80)

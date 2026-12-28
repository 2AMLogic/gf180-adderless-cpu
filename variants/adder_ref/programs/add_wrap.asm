; Wraps and non-wraps: every bit position carries once.
        LDA  A,#0x7F
        MOV  R0,#0x01
        ADD  A,R0          ; 0x80, C=0, Z=0
        LDA  A,#0xFF
        MOV  R1,#0xFF
        ADD  A,R1          ; 0xFE, C=1, Z=0
        LDA  A,#0x80
        MOV  R2,#0x80
        ADD  A,R2          ; 0x00, C=1, Z=1
        LDA  A,#0x01
        MOV  R3,#0xFF
        ADD  A,R3          ; 0x00, C=1, Z=1
        LDA  A,#0x00
        MOV  R4,#0x00
        ADD  A,R4          ; 0x00, C=0, Z=1
        LDA  A,#0xAA
        MOV  R5,#0x55
        ADD  A,R5          ; 0xFF, C=0, Z=0
        OUT  #3

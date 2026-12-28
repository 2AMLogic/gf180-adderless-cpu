; DR-0006's admission cases for ADD A,r, each followed by the branch
; that consumes its flags: 0xFF + 0x01 -> 0x00 (C=1, Z=1) and
; 0x01 + 0x02 -> 0x03 (C=0, Z=0), then the canonical SHL, which stays.
        LDA  A,#0xFF
        MOV  R0,#0x01
        ADD  A,R0
        JC   carried
        NOP
carried:
        LDA  A,#0x01
        MOV  R1,#0x02
        ADD  A,R1
        JNZ  plain
        NOP
plain:
        SHL

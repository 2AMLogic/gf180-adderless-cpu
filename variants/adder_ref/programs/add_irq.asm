; ADD's flags are live across an interrupt: the request is accepted at
; the OUT after the ADD, the handler adds under its own flags, and REI
; restores C=1 and Z=1 for the JC that follows.
        CALL init
        LDA  A,#0xFF
        MOV  R0,#0x01
        ADD  A,R0          ; 0x00, C=1, Z=1
        OUT  #2
        JC   carried
        NOP
carried:
        OUT  #3
        JMP  done
init:   REI
done:   NOP
        .org 0x700
        LDA  A,#0x30
        MOV  R1,#0x05
        ADD  A,R1          ; 0x35, C=0, Z=0 in the handler
        OUT  #4
        REI                ; restores C=1, Z=1

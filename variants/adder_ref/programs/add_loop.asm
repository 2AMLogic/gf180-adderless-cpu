; A running sum: 1 + 2 + ... + 10 = 55 (0x37), ADD inside a loop whose
; end is a DEC/JNZ on another register, then the sum to port 0.
        LDA  A,#0
        MOV  R0,#0
        MOV  R6,#10
loop:   INC  R0
        ADD  A,R0
        DEC  R6
        JNZ  loop
        OUT  #0

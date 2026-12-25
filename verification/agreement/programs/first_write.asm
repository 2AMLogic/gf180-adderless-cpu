; The first write after reset (DR-0005): R0 is unwritten until the
; closing edge of cycle 2 and comparable from cycle 3 on.  DR-0007's
; MOV X,X on a written register follows, then the flag boundaries on a
; register that was written.
        MOV  R0,#0x5A       ; the first write
        MOV  R1,R0          ; reads R0, now written
        MOV  A,R1           ; A = 0x5A
        MOV  R0,R0          ; a read of a written register: one cycle, no change
        MOV  R5,#0xFF
        INC  R5             ; 0xFF -> 0x00: C=1, Z=1
        DEC  R5             ; 0x00 -> 0xFF: C=1, Z=0
        MOV  R6,A
        CMP  A,R6           ; equal: Z=1, C=0
        NOP

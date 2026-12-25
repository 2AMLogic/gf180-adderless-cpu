; A two-byte fetch across the 0x7FF/0x000 wrap (DR-0005): the opcode at
; 0x7FF takes its operand from 0x000 and execution continues at 0x001.
; The byte at 0x000 is also the reset vector's JMP opcode (0x87), so it is
; the operand of every wrapped instruction, and 0x001 (NOP) is where they
; resume.  The family replaces the opcode at 0x7FF: LDA, MOV r,#, CALL and
; the four conditional branches, with Z=1 and C=0 set on the way.
        JMP  0x7E3          ; 0x000: 87 (shared), 0x001: E3 (shared)
        .org 0x002
        MOV  R2,A           ; what the wrapped instruction left in A
        MOV  R3,A
        LDA  A,#0
        MOV  R4,#0x44
        JMP  end
        .org 0x200
end:    JMP  end
        .org 0x387          ; every wrapped branch target: low byte 0x87
        NOP
        JMP  0x001
        .org 0x787          ; the wrapped CALL's target
        LDA  A,#0x66
        RET                 ; back to 0x001
        .org 0x7E3
        LDA  A,#0           ; Z=1, C=0 for the wrapped branches
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        NOP
        .org 0x7FF
        LDA  A,#0x87        ; C0 at 0x7FF; its 87 is the JMP at 0x000

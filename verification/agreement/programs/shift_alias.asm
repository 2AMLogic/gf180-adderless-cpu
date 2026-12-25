; SHL and SHR ignore the register field (DR-0001), so 0x71-0x77 and
; 0x79-0x7F are defined opcodes the assembler never emits.  Each is
; patched over the NOP at 0x002, after A is given a known value.
        LDA  A,#0x81
        NOP
        NOP
        NOP

; The SHR aliases 0x79-0x7F stay SHR on the adder-ref core (DR-0006
; changes only the SHL slot).  Each is patched over the NOP at 0x002,
; after A is given a known value.
        LDA  A,#0x81
        NOP
        NOP
        NOP

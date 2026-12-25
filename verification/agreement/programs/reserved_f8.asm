; DR-0005 method 1, the reserved-opcode halt: F8 E3 at 0x000.  The F8 is
; patched in (reserved_halt runs all fifty); the E3 behind it is the
; continuation the halted PC holds at.
        NOP
        NOP

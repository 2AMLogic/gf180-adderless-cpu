; The reserved byte at the top of the ROM (DR-0005): each of the fifty is
; patched over the NOP at 0x7FF; the held continuation is then 0x000.
        JMP  0x7FF
        .org 0x7FF
        NOP

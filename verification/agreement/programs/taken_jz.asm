; DR-0005 method 1, the taken JZ image.  Z=1 with IE=0 and an empty stack.
        LDA  A,#0
        JMP  0x010
        .org 0x010
        JZ   0x345
        .org 0x345
        NOP

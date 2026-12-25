; DR-0005 method 1, consecutive OUT and IN (port 5 drives 0x00 in IN cycle 2).
        LDA  A,#0xA5
        OUT  #3
        IN   #5
        NOP

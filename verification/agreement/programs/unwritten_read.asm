; DR-0007: MOV R0,R0 reads R0, so before any write to R0 the test fails.
        MOV  R0,R0
        NOP

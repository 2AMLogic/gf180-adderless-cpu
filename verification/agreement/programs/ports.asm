; All port transfer cases (DR-0003 verification method 3): OUT on every
; port, repeated OUTs, consecutive INs to one port with different data,
; INs to adjacent ports, OUT right after IN and IN right after OUT.
        LDA  A,#0x10
        OUT  #0
        OUT  #1
        OUT  #2
        OUT  #3
        OUT  #4
        OUT  #5
        OUT  #6
        OUT  #7
        LDA  A,#0x20
        OUT  #7             ; repeated OUT to the same port
        OUT  #7
        IN   #5             ; consecutive INs, different data
        IN   #5
        IN   #3             ; adjacent ports
        IN   #4
        IN   #4
        OUT  #4             ; OUT right after IN to the same port
        IN   #4             ; IN right after OUT
        OUT  #6
        IN   #6
        IN   #0
        IN   #1
        IN   #2
        JMP  done
        .org 0x100
done:   JMP  done

; WAI (DR-0005): waits at the boundary, enters on the request and resumes
; after the WAI.  The level at cycles 2 and 3 arrives while IE=0 and is lost.
        CALL init           ; 0x000
        WAI                 ; 0x002
        LDA  A,#0x44        ; 0x003: the resumed fetch
        MOV  R1,#0x11
        JMP  done
        .org 0x020
init:   REI
        .org 0x040
done:   JMP  done
        .org 0x701          ; vector 0x01
        MOV  R2,#0x77
        REI

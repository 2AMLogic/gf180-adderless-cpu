; The DR-0005 control-flow cases: each conditional branch taken and not
; taken, JMP and CALL with stack entries present, RET with several entries
; and with none.  Everything boots from reset at 0x000 with IRQ low.
        JMP  start          ; 0x000: the empty RET at the end returns here
start:  CLC                 ; Z=0, C=0
        JZ   n1             ; not taken: 2 cycles
n1:     JNZ  n2             ; taken: 3 cycles
n2:     JC   n3             ; not taken
n3:     JNC  n4             ; taken
n4:     STC                 ; C=1
        JC   n5             ; taken
n5:     JNC  n6             ; not taken
n6:     LDA  A,#0           ; Z=1
        JZ   n7             ; taken
n7:     JNZ  n8             ; not taken
n8:     LDA  A,#1           ; Z=0
        JZ   n9             ; not taken
n9:     JNZ  n10            ; taken
n10:    CLC                 ; C=0
        JC   n11            ; not taken
n11:    JNC  n12            ; taken
n12:    JMP  n13            ; JMP with an empty stack
n13:    CALL level1         ; CALL with an empty stack: entry 0 = back1
back1:  JMP  tail           ; reached with the stack empty again
level1: CALL level2         ; CALL with entry 0 present: entry 1 = back2
back2:  RET                 ; pops entry 1, returns to back1
level2: JMP  lvl2           ; JMP with two entries present
lvl2:   RET                 ; pops entry 1, returns to back2
tail:   RET                 ; empty stack: PC <- 0x000 and the JMP there

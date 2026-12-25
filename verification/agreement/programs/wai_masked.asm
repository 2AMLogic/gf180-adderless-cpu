; WAI with IE=0 waits until reset (DR-0004).  The second run is the reset:
; a legal ROM (taken_jz) resumes fetching.
        WAI
        NOP

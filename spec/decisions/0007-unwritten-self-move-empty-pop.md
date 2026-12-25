# DR-0007 — `MOV X,X` of an unwritten register, and the stack index after an empty pop

- **Status:** RATIFIED
- **Decides:** whether `MOV X,X` with X a never-written general register
  fails a test, and where the return-stack index points after an empty pop.
- **Clarifies:** DR-0001 § Class `00` (`MOV X,X`), DR-0002 § Reset state
  (read before write) and § Return stack rules (underflow), and DR-0005
  § The agreement rule (what counts as an architectural read). It changes no
  opcode, cycle count or target-table value, and edits none of those records.
- **Owns table rows:** none.

Ratification is this record's own PR merging after two independent reviews
(engineering and market); the `Status:` line above takes effect on that
merge ([README.md](../README.md)).

## Decision

### 1. `MOV X,X` reads X

`MOV X,X` with X one of `R0`–`R6` **is an architectural read of X**, like
every other class `00` instruction. If X has not been written since reset,
the program breaks DR-0002's read-before-write rule and **the test fails**:
the simulator refuses the instruction and the testbench scoreboard asserts.
It is not a first write, so the slot does not become valid.

This restricts test programs and firmware, not the encoding. The opcode
stays legal: the assembler accepts it, the CPU does not halt on it, and on a
written register (or on `A`, which reset defines) it is the one-cycle no-op
of DR-0001, changing no register value and no flag. After the offending
instruction on an unwritten X, the slot's contents remain indeterminate.

### 2. An empty pop does not move the index

A pop that finds no valid entry, by `RET` or by `REI`, **leaves the 3-bit
circular index unchanged** and changes no entry's validity. The next push
(`CALL` or interrupt entry) therefore fills the physical entry it would have
filled had the empty pop not happened.

The rest of the empty pop is as before: PC becomes `0x000` (DR-0002), and
`REI` still restores the saved Z and C and sets IE (DR-0001, DR-0004).

After reset the index names entry 0. After nine pushes and eight pops it
names entry 1, and an empty pop there leaves the next push going to entry 1.

## Options considered

- **`MOV X,X` reads X (chosen) vs is exempt as a no-op:** an exemption would
  add one special case to the read-before-write rule in the simulator, the
  scoreboard and every later netlist-stage check, and would need a further
  rule that the slot stays invalid. A program gains nothing from it: `NOP`
  is the one-cycle, one-byte no-op that names no register.
- **Index unchanged (chosen) vs still stepping back:** DR-0002 says a pop
  invalidates the entry it consumes, and an empty pop consumes none. Holding
  the index keeps "an empty pop changes no stack state" true. Stepping it
  would make the entry filled by the next push depend on how many underflows
  came before, with no use to a program.

## Effect on the implementation

Both decisions match what `sim/` and `rtl/` already did; neither needs a
behavior change. The tests that now require them are listed below.

## Verification method

For each item, the simulator and the RTL (cocotb) each have a directed test,
and a deliberately wrong behavior must make that test fail.

1. `MOV R0,R0` (`0x09`) before any write to `R0` fails; after
   `MOV R0,#imm8` it keeps the value and flags.
2. Push nine return addresses and pop eight, so the stack is empty with the
   index at entry 1. Pop once more, with `RET` in one run and `REI` in
   another, then `CALL`: the return address is in **physical entry 1** and
   all other entries are invalid.

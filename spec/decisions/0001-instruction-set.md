# DR-0001 — Instruction set

- **Status:** RATIFIED
- **Decides:** the opcode map, addressing modes, instruction semantics, the
  set of arithmetic capabilities, and the no-adder rule.
- **Owns table rows:** target-table rows 1 (data width), 2 (program
  address), 4 (arithmetic scope).
- **Supersedes:** the DRAFT rows in the pre-spec README.

## Statement of originality

The instruction set in this record is **original to this repository**. No
historical processor's opcode map, encoding structure, microarchitecture,
die layout, or manual text is copied, and no compatibility with any
historical part is claimed or intended — not in this record, not in the
assembler, not anywhere in this repo. The design's inspiration (a forum post
about a 1970s control processor that cannot add, linked from the README) is
acknowledged as inspiration only; it is not a source for anything technical
here, and this record deliberately does not import any detail from it.

Concretely, what this means for reviewers and future contributors:

- The encodings below were laid out for this ISA from its own structural
  rules (two-bit major classes, three-bit register fields, an 11-bit branch
  target split 3+8). They were not transcribed or adapted from any existing
  part's datasheet, programming manual, or die photograph.
- If a future change makes an encoding match a historical part by accident,
  that is a bug: file it, change the encoding, record the change.
- No instruction, addressing mode, or program idiom of any historical part
  is reproduced on purpose.

## The no-adder rule

The CPU must meet all three parts of the **no-adder** rule:

1. **ISA level:** there is no ADD, SUB, ADC, SBC, or any other instruction
   whose semantics are `a + b` or `a − b` over two arbitrary operands. The
   assembler rejects the mnemonics `ADD` and `SUB` (and every synonym) as
   errors. A "compare" instruction that is really a subtractor, or an
   "increment" that is really an adder, violates this rule just as much.
2. **Netlist level:** after synthesis, the netlist contains **zero**
   instances of the library's carry-propagate cells. The 7-track 5 V
   library ships `addf` (full adder) and `addh` (half adder) cells
   (verified in the library's `cells/` directory; see Evidence); those two
   cell names are excluded from the synthesis view and a post-synthesis
   check fails the build if either appears — including inside an
   incrementer, decrementer, or comparator.
3. **Gate structure:** forbid any network that combines two independently
   variable words into sum or difference bits through inter-bit carry or
   borrow, including ripple and lookahead implementations built from ordinary
   gates. The rule applies throughout the CPU, including control and address
   generation. For a fixed +1 step, bit i toggles when all lower input bits
   are one. For −1 it toggles when all lower bits are zero. Use unary prefix
   reductions for INC/DEC, sequential PC advance (one step per byte), and
   stack index updates. CMP reduces equal bits for Z and selects the ordering
   of the highest differing bit for C. It produces no difference word.

The ISA tests, cell inventory and mapped-cone inspection below are separate
acceptance checks. A comparator flag alone cannot distinguish a priority
comparator from a subtractor with discarded result bits.

## Registers named by the ISA

Every 3-bit field that names a register uses this mapping, including both
operands of register-to-register `MOV`.

| Field | `000` | `001` | `010` | `011` | `100` | `101` | `110` | `111` |
|---|---|---|---|---|---|---|---|---|
| Register | `A` | `R0` | `R1` | `R2` | `R3` | `R4` | `R5` | `R6` |

`MOV r,A` and `MOV A,r` cover register↔accumulator moves with no separate
opcode. See DR-0002 for the full state model and the rationale for eight
register slots.

Encoding consequence, stated so it cannot be "fixed" casually: **every
register field in this ISA is 3 bits.** A 16-register file does not fit the
8-bit instruction word with uniform single-byte register operations (a
4-bit field leaves no room for the opcode; 2-byte register ops cost cycles
and bytes). If a future revision wants more registers, the honest path is a
banked extension — a bank-select with the same 3-bit fields — adopted by its
own decision record, never by promoting reserved encodings ad hoc.

## Addressing modes

| Mode | Syntax | Encoded as |
|---|---|---|
| Implied | `SHL` | opcode only; operand is A |
| Register | `INC R3`, `MOV R6,A` | 3-bit register field in the opcode (`000` = A) |
| Register + immediate | `MOV R2,#imm8` | opcode byte, then one immediate byte |
| Absolute (program) | `JMP addr`, `CALL addr` | opcode byte carrying target bits [10:8], then one byte carrying bits [7:0] |
| Port | `OUT #p`, `IN #p` | 3-bit port field in the opcode |

There is no indirect, indexed, stack-relative or PC-relative addressing.
Control code addresses memory-like resources only through ports and
registers; the ISA has no data memory space.

### Instruction fetch

The 11-bit PC addresses a separate **2,048 × 8 read-only program store**
supplied by the integrator, outside the CPU placement core. The assembler
image initializes a combinational-read ROM in the testbench. In a chip the
integrator supplies an image-programmed ROM or equivalent zero-wait read
port. The CPU has no program-load instruction. Its dedicated output
`prog_addr[10:0]` selects a byte and input `prog_data[7:0]` returns it in
the same cycle, independently of the peripheral bus (DR-0003). Each fetch
consumes one byte at the closing rising edge. The next sequential address
wraps modulo 2,048, including between the two bytes of an instruction.
The environment must meet the DR-0006 fetch timing budget.

## Opcode map

Every instruction word is 8 bits; two-byte instructions fetch one following
byte. All reserved encodings are illegal: the assembler rejects them, the
simulator and the RTL halt as specified below and tested in DR-0005,
and no future revision will silently promote a reserved encoding
to a defined one — that takes a new decision record.

### Reserved opcode behavior

On the closing rising edge of the opcode fetch, consume the illegal byte,
advance PC once modulo 2,048 and assert `halt` together. This rule covers
all 50 reserved opcode bytes, including the branch and immediate/CALL
families that would otherwise have a following operand. The illegal
opcode has no operand fetch. A reserved byte used as the operand of a
defined two-byte instruction is ordinary data.

From the edge asserting `halt` until reset, hold PC and `prog_addr` at the
sequential continuation and consume no further ROM bytes. A, the GPRs,
Z, C, IE and the return stack retain their pre-fault values. Halt takes
priority over interrupt acceptance at the fault edge and prevents entry
even if an enabled IRQ is pending. There are no peripheral transfers
while halted: strobe, select and ACK are low and the CPU bus driver is
disabled. Reset clears halt and restores the reset state in DR-0002.

### Class `00` — MOV (register to register)

```
00 rrr sss   MOV dst,src   ; rrr selects dst, sss selects src
```

64 encodings, all defined. `MOV X,X` is legal and defined as a no-op (it
still costs one cycle; it does not touch flags).

### Class `01` — register and accumulator operations

```
01 ooo rrr   ; rrr: 000 means A where the operand is a register
```

| `ooo` | Mnemonic | Semantics (8-bit) | Flags | Cycles (target) |
|---|---|---|---|---|
| 000 | `INC r` | r ← r + 1 (mod 256) | C ← carry-out (r was 0xFF → C=1); Z ← result==0 | 1 |
| 001 | `DEC r` | r ← r − 1 (mod 256) | C ← borrow-out (r was 0x00 → C=1); Z ← result==0 | 1 |
| 010 | `AND A,r` | A ← A & r | Z ← result==0 | 1 |
| 011 | `OR A,r` | A ← A \| r | Z ← result==0 | 1 |
| 100 | `XOR A,r` | A ← A ^ r | Z ← result==0 | 1 |
| 101 | `CMP A,r` | no operand written; Z ← (A == r); C ← (A < r, unsigned) | Z, C | 1 |
| 110 | `SHL` | A ← A << 1; A[0] ← 0; C ← old A[7] | C, Z | 1 |
| 111 | `SHR` | A ← A >> 1; A[7] ← 0; C ← old A[0] | C, Z | 1 |

For `SHL`/`SHR` the `rrr` field is ignored by hardware; the assembler always
emits `000`.

Note on `CMP`: the magnitude result comes from the gate-level comparator of
the no-adder rule (equality from an XNOR tree, less-than from a priority
structure). `INC`/`DEC`
carry/borrow flags detect all ones/all zeros respectively.

### Class `10` — branches (defined instructions use an absolute 11-bit target)

```
10 ccc aaa   + [7:0]     ; ccc = 000..100: target = {aaa, byte1}, 11 bits
10 ccc aaa               ; ccc = 101..111: reserved, no operand
```

| `ccc` | Mnemonic | Taken when | Not-taken cycles | Taken cycles |
|---|---|---|---|---|
| 000 | `JMP addr` | always | — (2 total) | — (2 total) |
| 001 | `JZ addr` | Z = 1 | 2 | 3 |
| 010 | `JNZ addr` | Z = 0 | 2 | 3 |
| 011 | `JC addr` | C = 1 | 2 | 3 |
| 100 | `JNC addr` | C = 0 | 2 | 3 |
| 101 | reserved | — | — | — |
| 110 | reserved | — | — | — |
| 111 | reserved | — | — | — |

`JMP` is 2 cycles (it is always taken). The edge ending cycle 1
consumes the opcode and advances PC to the operand address. The edge
ending cycle 2 consumes the operand and commits the next PC for JMP or
a not-taken conditional branch (target or sequential continuation,
respectively). For a taken JZ, JNZ, JC or JNC, cycle 2 instead advances
PC to the sequential continuation and captures the target. Cycle 3
holds PC and `prog_addr` at that continuation, consumes no ROM byte,
and redirects PC to the captured target at its closing edge.
All sequential advances wrap modulo 2,048. Interrupt acceptance is at
the retiring instruction's boundary (DR-0004): cycle 2 for JMP or a
not-taken branch, cycle 3 for a taken conditional branch.

### Class `11` — immediate, port, stack and control operations

```
1100 rrr0  + imm8      MOV r,#imm8   (rrr = 000 is LDA A,#imm8)
1100 rrr1             reserved (no operand)
1101 0ppp              OUT #p   (p = 0..7)
1101 1ppp              IN #p    (p = 0..7)
1110 0000             RET
1110 0001             REI
1110 0010             WAI
1110 0011             NOP
1110 0100             CLC   (C ← 0)
1110 0101             STC   (C ← 1)
1110 0110..1110 1111  reserved
1111 0aaa  + [7:0]    CALL addr   ; 11-bit absolute target = {aaa, byte1},
                      ; encoded exactly like a class 10 branch target
1111 1aaa             reserved (no operand)
```

| Mnemonic | Semantics | Flags | Cycles (target) |
|---|---|---|---|
| `MOV r,#imm8` | r ← imm8 (rrr=000: `LDA A,#imm8`) | Z ← result==0 | 2 |
| `OUT #p` | fetch in cycle 1, present A and assert strobe[p] in cycle 2 (DR-0003) | none | 2 |
| `IN #p` | cycle 1: select[p] asserted; cycle 2: A ← data bus (see DR-0003) | Z ← result==0 | 2 |
| `RET` | PC ← pop() from return stack | none | 2 |
| `REI` | PC ← pop(); IE ← 1, restore saved Z/C (DR-0004) | IE, Z, C | 3 |
| `WAI` | advance PC once, then wait at the boundary for enabled interrupt entry (DR-0004) | — | 1 + wait + entry |
| `NOP` | nothing | none | 1 |
| `CLC` | C ← 0 | C | 1 |
| `STC` | C ← 1 | C | 1 |
| `CALL addr` | push PC (already advanced past both bytes); PC ← target | none | 3 |

IN and OUT consume their one-byte opcode and advance PC once modulo
2,048 at the closing edge of cycle 1, capturing the port index. Cycle 2
holds PC and `prog_addr` at the sequential continuation and consumes no
ROM byte. At the closing edge of cycle 2, OUT completes its external
transfer or IN loads A and updates Z, under the DR-0003 timing contract.
Both retire on that edge, their interrupt acceptance boundary. The
following instruction fetch starts at the held PC unless interrupt
entry intervenes.

CALL uses the same two byte-fetch edges and cycle-3 PC/address hold as
a taken conditional branch. The stack is untouched on the first two
closing edges. At the edge ending cycle 3, push the held sequential
continuation PC (including the overflow behavior in DR-0002) and
redirect PC to the captured target together. This edge retires CALL
and is its interrupt acceptance boundary.

RET consumes its opcode and advances PC modulo 2,048 at the edge ending
cycle 1. The return stack, including entry validity, is unchanged on
that edge. During cycle 2, hold PC and `prog_addr` at the sequential
continuation and consume no ROM byte. At the closing edge of cycle 2,
pop the return stack, invalidate the consumed entry and redirect PC to
its return address together (0x000 on underflow, per DR-0002). This edge
retires RET and is its interrupt acceptance boundary. Z, C and IE are
unchanged by RET.

REI uses the same opcode-fetch edge. Its two remaining cycles consume
no ROM bytes and hold PC and `prog_addr` at the sequential continuation.
At the edge ending cycle 2, pop the return stack and capture the return
address (including underflow), invalidating the consumed entry. At the
edge ending cycle 3, redirect PC to the captured address, restore Z/C
and set IE. This edge retires REI and is its interrupt acceptance
boundary (DR-0004).

## Full ISA summary

24 defined mnemonics: `MOV`, `LDA`, `INC`, `DEC`, `AND`, `OR`, `XOR`, `CMP`,
`SHL`, `SHR`, `JMP`, `JZ`, `JNZ`, `JC`, `JNC`, `OUT`, `IN`, `RET`, `REI`,
`WAI`, `NOP`, `CLC`, `STC`, `CALL`. What the set deliberately omits, and
what replaces it:

| Omitted | Replacement |
|---|---|
| ADD / ADC | `INC` in a loop; counting is event-driven, not arithmetic |
| SUB / SBC / negative operands | `DEC` in a loop; `CMP` for threshold tests |
| Bit-addressable memory | Load the mask with `MOV r,#imm8`, then apply it to A with `AND A,r`, `OR A,r` or `XOR A,r`. |
| Multi-level, prioritized interrupts | one level (DR-0004) |
| Multiply / divide | out of scope by charter: this is a control processor |
| Data memory (load/store) | registers hold all working state; I/O through ports |

## Evidence

- PDK primary source, library cell inventory (the `addf`/`addh` cells the
  netlist check must exclude): `google/globalfoundries-pdk-libs-gf180mcu_fd_sc_mcu7t5v0`,
  `cells/` directory listing, fetched 2026-11-19 from `main` @ `43beb45e4d32`
  — <https://github.com/google/globalfoundries-pdk-libs-gf180mcu_fd_sc_mcu7t5v0>
- Umbrella PDK repository (the standard-cell libraries the flow uses):
  `efabless/gf180mcu-pdk`, `libraries/` listing, fetched 2026-11-19 from
  `main` @ `ff2a6056a2e6` — <https://github.com/efabless/gf180mcu-pdk>
- Inspiration acknowledged, not a source: r/nicechips post linked from the
  README. Deliberately not consulted for any technical content of this
  record; no historical opcode map was compared against these encodings,
  because importing one is exactly what the charter forbids.

## Verification method

Maps to target-table rows 1, 2, 4.

1. **Assembler negative tests:** `ADD`, `SUB`, `ADC`, `SBC` and every
   reserved encoding are rejected with errors; every defined mnemonic
   assembles to exactly the encoding above.
2. **Simulator conformance:** the instruction-level simulator implements
   exactly the semantics and cycle counts of this record; a table-driven
   conformance suite exercises every defined opcode, every boundary value
   (0x00, 0xFF wraps, shift bit capture, flag outcomes).
   For each mask case, start with `A=0xA5`, then execute `MOV R0,#0x0F`
   (bytes `0xC2 0x0F`) followed by one of the operations below. Check the
   assembler bytes and the final A and Z in both the simulator and RTL.

   | Operation | Opcode byte | Final A | Final Z |
   |---|---|---|---|
   | `AND A,R0` | `0x51` | `0x05` | `0` |
   | `OR A,R0` | `0x59` | `0xAF` | `0` |
   | `XOR A,R0` | `0x61` | `0xAA` | `0` |

3. **Structural check:** forbid word add/subtract or ALU cells in the
   elaborated CPU before technology mapping. After mapping, flatten the
   CPU, expand library cell functions, and inventory all combinational cones
   between state elements, inputs and outputs. For each arithmetic or
   address-update cone, trace operand sources through muxes for each control
   selection. Require the fixed-step masks and CMP structure above. Reject
   cross-bit two-word sum/difference networks, unclassified cones and any
   `addf`/`addh` drive strength. Archive the cone inventory and verdict
   with the netlist. Run the checker against a mapped unary incrementer
   (must pass) and an explicit XOR/AND/OR two-word ripple adder (must fail
   the mapped check even with zero named adder cells).
4. **RTL agreement:** cocotb runs the same conformance programs against the
   RTL; per DR-0005, sim and RTL must agree cycle-for-cycle on every one.
   INC 0xFF must produce 0x00 with C=1, Z=1. DEC 0x00 must produce
   0xFF with C=1, Z=0.

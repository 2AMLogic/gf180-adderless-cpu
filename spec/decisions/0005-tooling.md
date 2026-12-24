# DR-0005 — Tooling

- **Status:** RATIFIED
- **Decides:** the software tooling this repo carries — assembler,
  instruction-level simulator — the RTL verification stack, and the
  agreement rule that binds the three.
- **Owns table rows:** target-table row 9 (tooling).
- **Supersedes:** the DRAFT "assembler and instruction-level simulator in
  this repo, agreeing with the RTL on every test program" row (kept; now
  with the agreement rule made testable and the stack laid out).

## Decision

This repo carries, and only this repo maintains:

| Tool | Location | Role |
|---|---|---|
| Assembler | `asm/` (new at build time) | The only way ISA text (DR-0001) becomes binary. Rejects every reserved/illegal encoding; emits listings with cycle counts. |
| Instruction-level simulator | `sim/` (new at build time) | **Cycle-accurate**: executes the ISA and models the I/O windows (DR-0003) and interrupt timings (DR-0004) at cycle resolution. |
| RTL testbenches | `verification/` | cocotb testbenches against the RTL; the conformance, flag, I/O, interrupt and agreement suites. |
| Synthesis / PnR | `flow/` | Yosys for synthesis; OpenROAD for place-and-route; driven through `klt` where a tool exists. |
| Layout evidence | `layout/`, `measurements/` | GDS + DRC/LVS via klayout-tools; measurements are append-only records. |

### The agreement rule (the row's teeth)

> For every test program in the suite, the assembler, the simulator and the
> RTL must agree — **cycle-for-cycle** — on the architectural state (A,
> initialized GPRs, PC, Z, C, IE, valid return entries), fetch address,
> halt, ACK, and strobe/select/bus ownership at every cycle.

- Cycle-accurate is the target; the fallback (row 9) is instruction-accurate
  agreement, meaning the state match is checked at instruction boundaries
  only. Retreating takes a decision record.
- The rule is enforced by the agreement suite: each test program runs in
  the simulator and on the RTL (cocotb) and the two traces are compared
  cycle-by-cycle (fallback: instruction-boundary-by-instruction-boundary).
  Sample both models at the same clock edges with the same ROM image,
  reset, IRQ waveform and external bus drivers. Check ownership and
  capture at the edges in DR-0003. For the architectural trace, sample
  the state after each rising edge's updates and the corresponding settled
  `prog_addr` for the ensuing cycle. Record whether that cycle consumes a
  ROM byte at its closing edge, including cycles with a held ROM address
  (DR-0001). A missing, extra or shifted cycle fails even when the final
  architectural state matches.
- On reset, clear a scoreboard of seven GPR validity bits. Mask only the
  contents of unwritten slots in comparisons. An architectural read from
  an invalid slot fails the test. A first write makes the slot comparable
  at that edge. An unknown bit in any defined value fails. For the stack,
  compare validity from reset and compare the PCs in valid entries.
- The suite covers, at minimum: every defined opcode (DR-0001 conformance
  set), every boundary flag case (DR-0002), all I/O timing windows
  (DR-0003), the interrupt entry/return paths (DR-0004), and the reserved-
  encoding halt-and-flag behavior.
- **Reserved encodings halt and flag:** consume the reserved opcode,
  advance PC once and assert `halt` on the same closing fetch edge
  (DR-0001). Hold PC and `prog_addr` at the continuation, with no further
  byte consumption until reset. Agreement includes this path.

### Tool roles and what is *not* built here

- cocotb is the RTL testbench framework; Icarus Verilog is the event
  simulator. Both are external dependencies of the harness — version pins
  belong to the harness bootstrap issue (#2), not to this record.
- The assembler and simulator are **in-repo and original**: they implement
  DR-0001 as written. No third-party assembler/simulator for this ISA
  exists (it is original), and none may be adopted without a decision
  record.
- Post-synthesis and post-layout simulation re-run the same cocotb suites
  with Icarus and the library's functional Verilog. The separate
  DR-0003 overlap check uses routed cell and interconnect delays to test
  select and bus ownership between clock edges.

## Options considered

- **Cycle-accurate simulator (chosen) vs instruction-accurate:** the ISA
  (DR-0001), the I/O model (DR-0003) and the interrupt budgets (DR-0004)
  all make claims *in cycles*. An instruction-accurate reference could not
  verify any of them; the fallback exists only as a cost retreat and
  invalidates those claims while active.
- **cocotb + Icarus (chosen):** named in the repo charter (README) and the
  standard open-source digital verification pairing; the harness issue (#2)
  owns versions and environment.
- **Trace comparison vs end-state comparison (chosen: trace):** comparing
  full traces catches extra/missing cycles, glitched strobes, and wrong
  interrupt timings that end-state comparison swallows.

## Evidence

- Tool project homes (roles only; versions pinned by #2): cocotb —
  <https://www.cocotb.org>; Icarus Verilog —
  <https://steveicarus.github.io/iverilog>; Yosys —
  <https://yosyshq.net/yosys/>; OpenROAD —
  <https://theopenroadproject.org>; klayout-tools —
  <https://github.com/2AMLogic/klayout-tools>.
- In-repo, as of this PR: `flow/README.md` documents the klt-driven
  synthesis/PnR conventions this record adopts.

## Verification method

Maps to target-table row 9.

1. **Agreement suite in CI:** every test program runs twice (sim, RTL);
   commit a cold-start invocation, program sources, input schedules and
   paired traces. A one-cycle shift in an otherwise correct trace must
   make the comparator fail. Compare the first write after reset, a
   two-byte fetch across wrap, interrupt between CMP and branch, WAI,
   reserved-opcode halt and back-to-back port transfers.

   Boot each control-flow case from reset at 0x000 with IRQ low. Assemble
   a separate 2 KiB ROM for each column (bytes in hex, in address order).
   Fill unused addresses with NOP (0xE3).

   | Start address | Taken JZ image | Wrapping CALL image |
   |---|---|---|
   | 0x000 | `C0 00 80 10` (LDA A,#0 then JMP 0x010) | `E3 C0 00 87 FF` (NOP, LDA A,#0, JMP 0x7FF) |
   | 0x010 | `8B 45` (JZ 0x345) | — |
   | 0x345 | `E3` (NOP) | — |
   | 0x3E3 | — | `E0` (RET) |
   | 0x7FF | — | `F3` (CALL 0x3E3, operand wraps to 0x000) |

   In the CALL image the byte 0xE3 at 0x000 serves as both the reset NOP
   and the target's low byte. Both setup sequences establish Z=1 with IE=0
   and an empty stack. PC and `prog_addr` coincide once settled in each
   listed cycle. The stack column gives valid entries at the cycle's start.

   | Instruction | Cycle | PC and ROM address | Byte consumed at closing edge | Valid stack entries |
   |---|---|---|---|---|
   | JZ | 1 | 0x010 | 0x8B | empty |
   | JZ | 2 | 0x011 | 0x45 | empty |
   | JZ | 3 | 0x012 | none | empty |
   | JZ | next fetch | 0x345 | 0xE3 | empty |
   | CALL | 1 | 0x7FF | 0xF3 | empty |
   | CALL | 2 | 0x000 | 0xE3 | empty |
   | CALL | 3 | 0x001 | none | empty |
   | RET | 1 (CALL's next fetch) | 0x3E3 | 0xE0 | entry 0 = 0x001 |
   | RET | 2 | 0x3E4 | none | entry 0 = 0x001 |
   | LDA | 1 (RET's next fetch) | 0x001 | 0xC0 | empty |

   At the closing edge of RET cycle 2, check that entry 0 becomes
   invalid and PC becomes 0x001 together. Check both traces exactly,
   then repeat for each conditional branch with its taken and not-taken
   flag values, JMP and CALL with valid stack entries already present,
   and RET with multiple valid entries or an empty stack.
   A redirect, byte consumption, stack push or pop one cycle early must
   fail agreement.

   For REI, boot a ROM with `F0 10 E3` (CALL 0x010, NOP) at 0x000
   and `E1` (REI) at 0x010, with unused bytes filled by NOP and IRQ low.
   The first CALL retires with entry 0 containing 0x002. Check this return:

   | Instruction | Cycle | PC and ROM address | Byte consumed at closing edge | Valid stack entries |
   |---|---|---|---|---|
   | REI | 1 | 0x010 | 0xE1 | entry 0 = 0x002 |
   | REI | 2 | 0x011 | none | entry 0 = 0x002 |
   | REI | 3 | 0x011 | none | empty |
   | NOP | 1 (REI's next fetch) | 0x002 | 0xE3 | empty |

   IE remains 0 throughout the three REI cycles and becomes 1 at the
   closing edge of cycle 3. Saved Z/C are restored on that same edge.

   **Handler helper returning with RET or early REI.** Boot each image
   from reset with IRQ low. Assemble the same program for both runs,
   changing only the helper's return opcode. Fill unused ROM with NOP.

   | Address | Instructions |
   |---|---|
   | 0x000 | `CALL 0x010`, `NOP`, `STC`, `JC 0x020` |
   | 0x010 | `REI` (bootstrap) |
   | 0x710 | `CALL 0x730`, `CLC`, `REI` (outer handler) |
   | 0x720 | `REI` (second handler) |
   | 0x730 | `RET` in the first image, `REI` in the second |

   Set the first request's qualifying sample E0 at bootstrap REI
   retirement. STC retires at E2 with C=1. Entry saves that carry and
   ACK pushes the foreground JC address (0x004). Supply vector 0x10.
   For the second request set E0 at the closing edge of the helper's
   cycle 2 in both images. Hold each IRQ until its ACK pin rises, then
   withdraw it. For each ACK the controller drives the vector under
   DR-0003's pin timing, using 0x20 on the second ACK.

   | Helper | Second IRQ acceptance | Second ACK pushes | Foreground JC at 0x004 |
   |---|---|---|---|
   | RET | Helper returns to CLC at 0x712 with IE=0. The level waits until outer REI restores C=1 and sets IE. Entry saves C=1. | 0x004 | Second REI restores C=1. JC takes 3 cycles and fetches 0x020. |
   | Early REI | Helper returns to 0x712 with IE=1. At E2 CLC retires with C=0. Entry overwrites saved C while the foreground PC is still stacked. | 0x713 | Second REI resumes the outer REI at 0x713. Outer REI reaches JC with C=0. JC takes 2 cycles and fetches 0x006. |

   Check both traces at every edge, including the return entries, saved
   flags, IE, ACK and fetch address. Both runs must service exactly two
   requests and reach JC with an empty stack.

   For consecutive OUT and IN, boot with `C0 A5 D3 DD E3` at 0x000
   (LDA A,#0xA5, OUT #3, IN #5, NOP), IRQ low, unused ROM filled with
   NOP. Drive 0x00 from port 5 in IN cycle 2 under the DR-0003 contract.
   Use the settled select/strobe values and bus owner in the transfer
   window after any previous driver's release.

   | Instruction | Cycle | PC and ROM address | Byte consumed at closing edge | strobe | select | Bus in transfer window | A, Z at cycle start |
   |---|---|---|---|---|---|---|---|
   | OUT #3 | 1 | 0x002 | 0xD3 | 0x00 | 0x00 | high-Z | 0xA5, 0 |
   | OUT #3 | 2 | 0x003 | none | 0x08 | 0x00 | CPU, 0xA5 | 0xA5, 0 |
   | IN #5 | 1 | 0x003 | 0xDD | 0x00 | 0x20 | high-Z | 0xA5, 0 |
   | IN #5 | 2 | 0x004 | none | 0x00 | 0x20 | port 5, 0x00 | 0xA5, 0 |
   | NOP | 1 (IN's next fetch) | 0x004 | 0xE3 | 0x00 | 0x00 | high-Z | 0x00, 1 |

   The OUT receiver samples 0xA5 at the OUT cycle-2 closing edge.
   A and Z change only at the IN cycle-2 closing edge. ACK stays low
   and C, IE and stack validity retain their reset values throughout.
   Check the trace and the subcycle windows in DR-0003. A one-cycle
   late PC advance or a second byte consumed in either transfer fails.

   For illegal-opcode agreement, inject the raw ROM bytes `F8 E3`
   at 0x000 with IRQ low and fill unused addresses with NOP. From reset
   the expected trace is:

   | Cycle | PC and ROM address | halt at cycle start | Byte consumed at closing edge |
   |---|---|---|---|
   | 1 (illegal fetch) | 0x000 | 0 | 0xF8 |
   | 2 | 0x001 | 1 | none |
   | 3 and subsequent cycles until reset | 0x001 | 1 | none |

   A, Z, C, IE and stack validity stay at their reset values; strobe,
   select and ACK stay low and the data bus stays high-Z. Repeat with
   each of the 50 reserved opcode bytes. To test wrapping, boot with
   `87 FF` (JMP 0x7FF) at 0x000 and the reserved byte at 0x7FF.
   The held continuation is then 0x000. Check that a reserved value in a
   legal immediate or address operand executes as data. To test the
   IRQ priority, boot `F0 10 E3 F8 E3` at 0x000 and `E1` at 0x010
   (CALL init, NOP, illegal byte, NOP, with REI at init). Schedule the
   qualifying IRQ sample E0 on the REI retirement edge, so E1 is the
   NOP retirement edge and E2 is the illegal fetch edge (DR-0004).
   IE is 1 and the request is eligible at E2. Hold IRQ high and verify
   that halt wins at E2, PC and `prog_addr` hold at 0x004 and no interrupt
   stack push or ACK occurs through both entry deadlines and until reset.
   A late halt or extra consumption of 0xE3 fails. This is the halt
   exception to the DR-0004 entry deadlines.

   Repeat at the same IRQ phase with the byte at 0x003 replaced by E3
   (NOP) and vector 0x42 supplied in response to the ACK pin under
   DR-0003. At E2 the NOP retires, PC
   advances to 0x004, IE clears and ACK starts. At E3 ACK ends, the CPU
   captures 0x42 and pushes 0x004. At E4 PC becomes 0x742 and the first
   handler fetch starts. Require four elapsed periods from E0 to fetch
   on this trace and check the pin-to-fetch bound under the DR-0004
   sampling assumptions. A missing or delayed entry fails the legal
   trace. Verify that reset clears halt and a legal reset ROM resumes
   fetching.
2. **Assembler negative tests** (shared with DR-0001's verification):
   reserved encodings and `ADD`/`SUB` rejected; listings carry cycle
   counts matching DR-0001. Inject raw reserved bytes into the ROM for the
   halt tests, independently of the assembler's refusal to emit them.
3. **Stage extension:** the same suites re-run against post-synthesis and
   post-layout netlists; agreement must hold at every stage before any
   result is recorded in `measurements/`.
4. For a representative I/O control loop, publish occupied ROM bytes,
   peak live data registers (including A), and maximum return-stack
   occupancy including interrupt service. Report cycles per iteration
   and elapsed time at the stated clock.

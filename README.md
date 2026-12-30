# gf180-adderless-cpu

An Adderless control processor on the [gf180mcu](https://github.com/google/gf180mcu-pdk) open PDK,
designed by AI agents driving
[klayout-tools](https://github.com/2AMLogic/klayout-tools) and the open-source
flow — cocotb + Icarus for verification, Yosys and OpenROAD for implementation.

It is a deliberately minimal 8-bit control processor with no adder: it can increment, decrement, compare, test and set bits, and branch, which is everything a state machine needs and nothing more.

**Where the idea came from.** Leaving the adder out is a real engineering choice: it makes the processor small and fast for control work. This repo builds a modern open one to measure how much that choice still buys. The prompt was a post on r/nicechips, a forum where engineers share parts they admire: [a 1970s control processor that "can't even add"](https://www.reddit.com/r/nicechips/comments/ipeqek/hp_18201691_inside_the_hp_nanoprocessor_a/). This repo is an original design of the same kind of part, not a copy of the one in the post.

## Status

```
Area (measured, post-layout): 0.057982 mm²
Design stage: layout-DRC-LVS-clean
```

<!-- The two fields above are a fixed-location summary a chip-level integrator reads without parsing
     the prose below, so the keys, their spelling, and their order do not change.

     Area (measured, post-layout): the as-built area of a DRC-clean,
     LVS-matched layout, as a number with units (e.g. 1.059 mm²), taken from
     this repo's own committed measurement. Never a target, a plan, or an
     estimate — the ratified bound is the AREA row of the target-specification
     table below. Until a layout exists, the literal "not yet measured".

     Design stage: exactly one token, from this ladder, in order —
     spec | schematic-sim | layout-DRC-LVS-clean | extracted-verified | silicon
     — describing what this repo has produced and recorded evidence for, never
     what it is aiming at. One token; not a range, not a hedge, not prose. -->

The CPU RTL passed all 35 directed tests in zero-delay simulation.
The assembler, simulator and RTL agreed cycle by cycle on all 24 programs
in the agreement suite. Two additional tests verified opcode coverage and
rejection of altered traces. [CPU test results](verification/evidence/cpu.json)
· [Agreement results](verification/evidence/agreement.json)

The hold-repaired netlist used for layout is proved equivalent to the RTL,
every output and next-state bit, with zero-delay PDK cell semantics
(`make flow-equiv`; [method and assumptions](flow/README.md#equivalence-of-the-mapped-core-and-the-rtl-issue-109)
· [proof record](flow/evidence/cpu-equiv.json)). Timing is not part of the proof.

The instruction set is original to this repo. The design excludes adders
and multipliers and makes no compatibility claim with any historical part.

The routed core (`make flow-cpu-par`) has no detailed-route violations and
no unrouted nets. DRC is clean, LVS matches for signals and supplies, and
the supply ERC is clean. The DRC deck does not settle the 15 µm tap-distance
rules; a [separate measurement](flow/README.md#tap-distance) does.
The core placement area is **0.057982 mm²**, which misses the 0.05 mm²
target and is within the 0.08 mm² fallback. Extracted timing at 10 MHz
**passes** at all five corners, both output loads and both input slews; the
closest margins are 0.023 ns on the `data_oe` release and 0.005 ns on hold
([#107](https://github.com/2AMLogic/gf180-adderless-cpu/issues/107)). The
pre-layout netlist estimates still record a `data_oe` hold miss. The
routed netlist passes the no-adder check, the directed tests and the
agreement suite at zero delay.
[Physical flow results](flow/README.md#cpu-physical-flow-issue-86)

The with-adder comparison (DR-0006 row 11) is recorded, as pre-layout
estimates: against the same core with `ADD A,r`, leaving the adder out
saves 2.5% of the summed cell area and 5.9% of the estimated power at the
nominal view. The lowest fmax estimates differ by 0.0005 MHz. Both cores
run the fixed increments in 16 bytes and 20 cycles with INC. Summing
four input bytes takes 16 cycles with ADD and 83–116 cycles with the
adderless carry loop. [Comparison record](measurements/README.md)

## Built agent-native

Every specification, decision record, testbench, and line of documentation in
this repo is produced by AI agents working from a ratified spec and an
append-only evidence trail — not human-authored work that agents merely
assisted with. Verification is the product: every claim traces to a recorded
result. Where the agents hit friction with the open-source tooling — most often
[klayout-tools](https://github.com/2AMLogic/klayout-tools) — that friction gets
filed as a public issue against the tool itself, so the fix benefits everyone
using gf180mcu, not just this repo.

## Target specification

Every value is carried by a decision record under [spec/](spec/) — see
[spec/target-table.md](spec/target-table.md) for the full table with the
verification method per row.

| Parameter | Target | Fallback | Stretch |
|---|---|---|---|
| Data width | 8 bits | — | — |
| Program address | 11-bit PC, 2 KiB external program ROM | 10 bits (1 KiB) | 12 bits (4 KiB, new addressing decision) |
| Registers | 7 general registers plus an accumulator (eight 3-bit-addressable register slots); 8-entry return stack | — | 16 registers via a banked extension (future decision record) |
| Arithmetic | increment, decrement, compare, shift, logic; no add or subtract instruction, and no two-word carry/borrow adder in any CPU logic | compare restricted to equality | — |
| I/O | 8 output strobes, 8 input selects, one shared 8-bit bus. DR-0003 specifies write-enable, select and data timing. | 4 strobes, 4 selects | — |
| Interrupt | one level, vectored; entry ≤ 8 cycles from qualifying first-stage IRQ sample E0 to first handler fetch (≤ 9 periods from pin assertion under the DR-0004 sampling assumptions) unless a reserved opcode halts the CPU before acceptance or on the would-be acceptance edge; return ≤ 4 cycles | fixed vector, entry ≤ 12 cycles from E0 with the same halt exception | return ≤ 2 cycles |
| Supply | 5 V on `gf180mcu_fd_sc_mcu7t5v0` | — | analysis-only closure at the library's 3.30 V corners |
| Clock | ≥ 10 MHz at 5 V, with external ROM and interconnect delay ≤ half a clock period from valid address to valid data (50 ns at 10 MHz) | ≥ 6 MHz | ≥ 25 MHz |
| Tooling | assembler and cycle-accurate simulator in this repo, agreeing with the RTL on every test program | instruction-accurate agreement | — |
| AREA | ≤ 0.05 mm² CPU placement core, excluding program ROM and pads | ≤ 0.08 mm² | ≤ 0.03 mm² |
| With-adder comparison | named baseline, common flow and defined deltas | — | make and record the measurement |

## Repo layout

```
asm/           assembler for the instruction set (stdlib Python)
flow/          synthesis + place-and-route (Yosys, OpenROAD)
layout/        GDS + DRC/LVS reports (klayout-tools driven)
measurements/  verified design measurements + silicon characterization
rtl/           Verilog sources
signoff/       block manifest and graded T1 baseline (no tier claimed)
sim/           cycle-accurate instruction-level simulator
spec/          ratified spec + decision records
tools/         verification runners and structural checks
verification/  cocotb testbenches
WORK_LOG.md    chronological record of merged PRs and closed issues (Guide)
WORK_PLAN.md   backlog snapshot from GitHub label state (Guide)
```

## License

Apache License 2.0 — see [LICENSE](LICENSE).

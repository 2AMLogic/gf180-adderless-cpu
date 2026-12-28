# measurements

Append-only evidence from verified design runs before tape-out and
silicon characterization after tape-out. Record the DRC-clean, LVS-matched
CPU core outline and measurement boundary (DR-0006), the with-adder
comparison results and the supporting flow revisions here.

| Record | What it is |
| --- | --- |
| [`adder-ref-comparison.json`](adder-ref-comparison.json), [`adder-ref-comparison.md`](adder-ref-comparison.md) | The with-adder comparison of DR-0006 row 11 (issue #87): the product core and the `adder-ref` baseline through one flow, pre-layout estimates. The table is generated from the record. |

## With-adder comparison (DR-0006 row 11, issue #87)

**These are pre-layout estimates.** Cell area is summed from the
`tt_025C_5v00` Liberty view over the mapped netlist; timing is `klt sta`
netlist estimate with zero wire delay and an ideal 100 ns clock under the
DR-0006 interface budgets; power is OpenROAD's estimate at engine-default
activity and estimate-only parasitics. An STA fmax is not a demonstrated
clock meeting setup and hold. DR-0006 measures row 10 on the routed
placement outline and row 8 on extracted timing; neither is claimed here.

Recorded at `main` `4474df5`: product core `e62f33f73cb4`, baseline core
derived from it by `variants/adder_ref/generate.py` (`374e2e388b30`), klt
0.9.2, Yosys 0.67+post `b8e7da6f`, OpenROAD 26Q3-1510, Icarus 13.0,
open_pdks `f6eeac7d`, library `gf180mcu_fd_sc_mcu7t5v0`. Both cores went
through the same synthesis, hold repair, five-view timing and power
estimates in one run of `flow/flow_compare.py`; only the product's
`addf`/`addh` exclusion was lifted for the baseline. Every number below
is in `adder-ref-comparison.json` with the netlist, request and tool
hashes it came from; `make compare` re-runs the flow and requires the
record and the table to reproduce.

### What leaving the adder out buys

Deltas are adderless minus adder-ref, in percent of the reference.

| Metric (and the netlist it comes from) | adderless | adder-ref | delta |
| --- | ---: | ---: | ---: |
| Cells, as synthesized | 1,176 | 1,191 | −15 (−1.3%) |
| Cells, after hold repair | 1,234 | 1,247 | −13 (−1.0%) |
| Summed cell area, as synthesized (µm²) | 34,875.1 | 35,759.8 | −884.7 (−2.5%) |
| Summed cell area, after hold repair (µm²) | 38,137.2 | 38,912.1 | −774.9 (−2.0%) |
| Critical path: `klt sta`, 100 ns, limiting view `ss_125C_4v50`, 50 fF / 1.0 ns (repaired netlist) | `prog_data[4]` → IN select latch, fmax 10.6757 MHz | the same path, fmax 10.6752 MHz | +0.0005 MHz (0.0%) |
| ABC critical-path estimate at synthesis, no constraints (as synthesized) | 4,878.9 ps | 5,327.9 ps | −449.0 ps (−8.4%) |
| Estimated power, `tt_025C_5v00`, 50 fF, 100 ns (repaired netlist) | 2.4914 mW | 2.6465 mW | −0.1551 mW (−5.9%) |
| Worst hold slack, `ff_n40C_5v50`, 10 fF / 0.1 ns, `klt sta` (repaired netlist) | −0.002 ns | −0.002 ns | 0 |

- **Area: 2.5% of the summed cell area, 15 cells**, before hold repair;
  2.0% and 13 cells after it. The difference is spread over the cell
  histogram (both histograms are in the record), not a block of adder
  cells: ABC did not choose the library's `addf`/`addh` cells even with
  the exclusion lifted and mapped the adder to ordinary gates, and the
  baseline's INC/DEC/CMP logic is the product's text, which DR-0006 lets
  synthesis collapse onto the adder only "where the synthesis tool
  chooses". It did not choose to. A designer who restructured INC, DEC
  and CMP onto one adder might land below the baseline; this record does
  not measure that.
- **Critical path: unchanged.** Both builds are limited at `ss_125C_4v50`
  by the same path, the live ROM decode of an IN opcode into the select
  latch (`latch_setup`, slack 0.000 at 100 ns), which ADD does not touch.
  The adder does lengthen ABC's own unconstrained estimate by 8.4%, but
  that path is not the one that limits either core under the DR-0006
  budgets. Setup slack is 0.000 at every view for both; the worst
  OUT-release slack is 0.004 ns (`adderless`, `ss_125C_4v50`) and 0.008 ns
  (`adder-ref`).
- **Power: 5.9% less**, as an estimate at engine-default activity on
  estimate-only parasitics. It scales with the cells removed; it is not a
  measurement and does not include wire or clock-tree power.
- **One recorded hold miss on each core, the same one**: −0.002 ns at
  `ff_n40C_5v50`, 10 fF / 0.1 ns, in `klt sta`'s zero-slew reading. This
  is the product's residual from PR #88 (hold repair runs with the
  specified 0.1 ns clock slew), reproduced unchanged on the baseline;
  every reading with the specified clock slew meets hold. Recorded for
  both, tuned for neither. `make compare` therefore returns 1, like `make
  flow-cpu`.

### Admission (DR-0006)

- The product's structural no-adder check passes on the repaired
  netlist (no adder cell, no two-word carry, 609 cone ends classified);
  the **baseline is rejected**: the `$add` cell before mapping, 69
  two-word carry signatures on the mapped netlist (for example
  `r6[1] ^ a[1] ^ (r6[0] & a[0])` at gate `_1236_`, an `xor2_1`) and 17
  cone ends its classifier gave up on (`incomplete`). The gate-built
  ripple-adder control of `flow_cpu.py` is unchanged and still rejected.
- The product's 35 directed tests and 26 agreement tests pass on its RTL
  and mapped netlist. The baseline's 41 directed tests (the product's 33
  that never fetch `0x71`-`0x77`, unchanged, plus ADD's own) and 32
  agreement tests pass on its RTL and mapped netlist; the 23 shared
  programs' 1,955 trace rows reproduce the product's committed traces
  byte for byte on the baseline, and its seven ADD programs' 231 rows
  reproduce `variants/adder_ref/traces/`. 0xFF + 0x01 → 0x00 (C=1, Z=1)
  and 0x01 + 0x02 → 0x03 (C=0, Z=0) are checked on each of the seven
  encodings, on RTL and mapped.
- Control: the product RTL through the baseline's suite fails exactly
  the eight ADD tests and passes every shared one.

### Programs: cycles and bytes

Each workload is written to one specification for both cores: same
inputs, same result (A, Z and the bytes written to the ports), same final
instruction. Cycles run from reset to the edge that retires that final
OUT. On the adderless core the addition is written two ways: `INC` in a
loop (DR-0001's named replacement, one pass per unit of the addend) and
the XOR/AND/SHL carry-propagation loop. Neither produces the carry-out
flag C.

| Workload | adder-ref | adderless, INC loop | adderless, carry loop |
| --- | --- | --- | --- |
| `poll`: three bytes between ports, no addition | 6 B, 12 cy | 6 B, 12 cy (same source) | |
| `dr0006_cases`: 0xFF+0x01, 0x01+0x02, 0x00+0x00, 0x7F+0x01 | 24 B, 28 cy | **16 B, 20 cy** (−33% B, −29% cy) | 40 B, 242 cy |
| `incr5`: a byte plus 5 (zero / nonzero / wraps) | 5 B, 7 cy | 9 B, 31 cy | 15 B, 17 / 17 / 94 cy |
| `byte_sum4`: sum of four port bytes (no wrap / wraps) | 11 B, 16 cy | 26 B, 1,881 / 1,886 cy | 26 B, 116 / 83 cy |
| `sum1to10`: 1 + 2 + … + 10 in a loop | 12 B, 67 cy | 26 B, 452 cy | 26 B, 326 cy |

- **Where the adderless core wins**: fixed increments of one (and two, as
  two `INC`s). `INC A` is one byte and one cycle where the baseline must
  first load a register (`MOV R,#1`, two bytes, two cycles) before its
  one-byte `ADD`: `dr0006_cases` is 33% smaller and 29% faster on the
  adderless core. This is the case DR-0001's "counting is event-driven"
  replacement was named for. Control code that adds nothing is identical
  on both cores (`poll`).
- **Where leaving the adder out loses**: every other addition. It costs
  67% to 200% more program bytes, and with the carry loop 143% to 1,243%
  more cycles; with the INC loop, whose cost is proportional to the
  addend's value, 343% to 11,687% more cycles. The INC loop is the better
  adderless strategy only while the addend stays tiny; the carry loop,
  which costs one round per carry propagation and needs two scratch
  registers, is better everywhere else but is the worst on bytes when
  inlined for a constant. A sum that wraps is the carry loop's worst case
  (0xFB + 5: eight rounds, 94 cycles against 7).

The interpretation is the record's: for this ISA, leaving the adder out
saves about 2.5% of the cell area and about 6% of the estimated power,
costs nothing on the critical path, and moves the price of addition into
program size and cycles, where it is paid only by programs that add.

### What this record does not establish

- Routed area (row 10) or extracted timing (row 8): no layout of either
  core exists. The summed cell area is not a placement outline; the fmax
  is not a clock demonstrated to meet setup and hold.
- The baseline as a designer would build it: with INC, DEC and CMP
  restructured onto the adder, or with the adder mapped to `addf`/`addh`
  by hand. The record measures the baseline as DR-0006 defines it.
- A power measurement: 5.9% is OpenROAD's estimate under its default
  activity, with estimate-only parasitics, on the same frequency and
  constraints for both cores.

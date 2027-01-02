# measurements

Append-only evidence from verified design runs before tape-out and
silicon characterization after tape-out. Record the DRC-clean, LVS-matched
CPU core outline and measurement boundary (DR-0006), the with-adder
comparison results and the supporting flow revisions here.

| Record | What it is |
| --- | --- |
| [`adder-ref-comparison.json`](adder-ref-comparison.json), [`adder-ref-comparison.md`](adder-ref-comparison.md) | The with-adder comparison of DR-0006 row 11 (issue #87): the product core and the `adder-ref` baseline through one flow, pre-layout estimates. The table is generated from the record. This is the current run (netlists `d9815ec501bc` / `e1067605760e`, issue #107); `make compare` checks it. |
| [Superseded comparison, 2026-12-30](adder-ref-comparison-2026-12-30-83133d8b4e381c7d7904a6894e7b4928490f78a8e7edacbab4e3d6eba04679fd.json), [its table](adder-ref-comparison-2026-12-30-83133d8b4e381c7d7904a6894e7b4928490f78a8e7edacbab4e3d6eba04679fd.md) | The same comparison on netlists `d9815ec501bc` / `e1067605760e`, before the hold step resized the `data_oe` pin stage, kept byte for byte. Superseded by the run above (issue #107). The `.md` names its `.json` by the current file name; read this pair together. |
| [Superseded comparison](adder-ref-comparison-2026-12-29-19b2e33e9dd777c87e49e2860343aece7b2e6baf3c74e0268ab74e5a8afa5f6a.json), [its table](adder-ref-comparison-2026-12-29-19b2e33e9dd777c87e49e2860343aece7b2e6baf3c74e0268ab74e5a8afa5f6a.md) | The same comparison as of `bb03c2c` (netlists `cbed5bc53c5f` / `6b81241d7d64`, the four-buffer `data_oe` chain), kept byte for byte. Superseded by the run above because the hold step changed the `data_oe` pin stage (issue #107). The `.md` names its `.json` by the current file name; read this pair together. |
| [CPU core area](cpu-core-area-2027-01-02-64a334f997b5ec9e75a8bc0f6fb71770ad74c458213e54973810781d5432b61a.json) | DR-0006 row 10 on the same route as the record below, re-recorded so that the ERC step names its supply spec (issue #156): 0.057982 mm², target missed, within fallback. |
| [Same route, ERC record without its spec path](cpu-core-area-2026-12-30-175e2c6b55e976161e9181b58591bfeafb847ef7935ba054e7a0d12faeddede6.json) | DR-0006 row 10 on the route that passes extracted timing (65 % utilization, resized `data_oe` stage; issue #107): 0.057982 mm², target missed, within fallback. |
| [Route with the first `data_oe` stage](cpu-core-area-2026-12-30-c6053e4cee6f2a266c581f1a27fd356e6043a6d2f833ea80e45bacf11a03d805.json) | DR-0006 row 10 on the route with the `data_oe` pin stage and `buf_8` clock tree (issue #107): 0.053093 mm², target missed, within fallback. |
| [Earlier repaired route](cpu-core-area-2026-12-30-1c8da806f1864e5d8e847c614fdd33f6999543df966b7bf88a2b362d7b87d4fc.json) | DR-0006 row 10 on the route repaired after placement and clock-tree synthesis (issue #107): 0.052838 mm², target missed, within fallback. |
| [Previous route](cpu-core-area-2026-12-29-33454ee7f28be1ab3bbbfccc870e74431890a60fd1923cf8df5043791ca040a5.json) | DR-0006 row 10 on the routed, DRC-clean, LVS-matched core (issue #103): 0.052838 mm², target missed, within fallback. |
| [Earlier attempt](cpu-core-area-2026-12-28.json) | Attempted outline of the unrouted core (issue #86). Superseded by the record above: the core now routes. |

## CPU placement core

`make flow-cpu-par-write` records the placement outline against DR-0006 row
10. Each new `cpu-core-area-<date>-<digest>.json` embeds that run's seven
physical-flow step records under `evidence`. The digest covers the complete
measurement and its evidence, so separate attempts on the same day retain
their supporting data. The latest `flow/evidence/cpu-area.json` identifies
the measurement used in check mode. An achieved area requires a completed
route of the identified hold repair, clean DRC and matching LVS.

The original `cpu-core-area-2026-12-28.json` records an attempted outline.
Before a new write replaces its latest step files, the runner copies their
contents into a measurement bundle alongside this original.

## With-adder comparison (DR-0006 row 11, issue #87)

**These are pre-layout estimates.** Cell area is summed from the
`tt_025C_5v00` Liberty view over the mapped netlist; timing is `klt sta`
netlist estimate with zero wire delay and an ideal 100 ns clock under the
DR-0006 interface budgets; power is OpenROAD's estimate at engine-default
activity and estimate-only parasitics. An STA fmax is not a demonstrated
clock meeting setup and hold. DR-0006 measures row 10 on the routed
placement outline and row 8 on extracted timing; neither is claimed here.

Source cores, netlist, request and tool hashes are in the generated
table's [provenance](adder-ref-comparison.md#provenance) and in
`adder-ref-comparison.json`. Both cores went through the same synthesis,
hold repair, five-view timing and power estimates in one run of
`flow/flow_compare.py`; only the product's `addf`/`addh` exclusion was
lifted for the baseline. `make compare` re-runs the flow and requires the
record and the table to reproduce.

### What leaving the adder out buys

Deltas are adderless minus adder-ref, in percent of the reference.

| Metric (and the netlist it comes from) | adderless | adder-ref | delta |
| --- | ---: | ---: | ---: |
| Cells, as synthesized | 1,173 | 1,188 | −15 (−1.3%) |
| Cells, after hold repair | 1,239 | 1,253 | −14 (−1.1%) |
| Summed cell area, as synthesized (µm²) | 34,848.8 | 35,733.5 | −884.7 (−2.5%) |
| Summed cell area, after hold repair (µm²) | 38,532.3 | 39,362.1 | −829.8 (−2.1%) |
| Lowest `klt sta` fmax estimate, `ss_125C_4v50`, 50 fF / 1.0 ns (repaired netlist) | 10.6757 MHz | 10.6752 MHz | +0.0005 MHz (0.0%) |
| ABC critical-path estimate at synthesis, no constraints (as synthesized) | 4,878.9 ps | 5,327.9 ps | −449.0 ps (−8.4%) |
| Estimated power, `tt_025C_5v00`, 50 fF, 100 ns (repaired netlist) | 2.4914 mW | 2.6465 mW | −0.1551 mW (−5.9%) |
| Worst hold slack, `ff_n40C_5v50`, 10 fF / 0.1 ns, `klt sta` (repaired netlist) | −0.017 ns | −0.002 ns | −0.015 ns |

- **Area: 2.5% of the summed cell area, 15 cells**, before hold repair;
  2.1% and 14 cells after it. The difference is spread over the cell
  histogram (both histograms are in the record), not a block of adder
  cells: ABC did not choose the library's `addf`/`addh` cells even with
  the exclusion lifted and mapped the adder to ordinary gates, and the
  baseline's INC/DEC/CMP logic is the product's text, which DR-0006 lets
  synthesis collapse onto the adder only "where the synthesis tool
  chooses". It did not choose to. A designer who restructured INC, DEC
  and CMP onto one adder might land below the baseline; this record does
  not measure that.
- **Timing.** At the fixed 100 ns period, the worst setup path at
  `ss_125C_4v50` runs from `prog_data[4]` to the IN select latch on
  both builds. The latch borrows time, giving a reported input slack
  of 0.000 ns. The [per-view table](adder-ref-comparison.md#timing-and-power-netlist-estimates-at-100-ns)
  lists those paths separately from the fmax estimates. KLT supplies
  no path for the frequency estimate. ABC's unconstrained critical-path
  estimate at synthesis is 8.4% shorter on the adderless build.
  The worst OUT-release slack, at `ss_125C_4v50`, 50 fF / 1.0 ns, is
  +0.524 ns on `adderless` and **−2.665 ns** on `adder-ref` (arrival
  7.165 ns against 4.5 ns). The baseline also misses at 10 fF / 0.1 ns
  (−2.440 ns) and at `ss_n40C_4v50` (−0.581 / −0.378 ns). The hold step's
  `data_oe` pin stage was chosen for the product core, and on the baseline
  hold repair also puts a delay cell ahead of it, so the baseline's pin
  timing is a recorded miss and not a like-for-like result.
- **Power: 5.9% less**, as an estimate at engine-default activity on
  estimate-only parasitics. The power estimate excludes wire and
  clock-tree power.
- **Recorded misses.** At `ff_n40C_5v50`, `adderless` misses `data_oe`
  hold by up to 0.161 ns (`klt sta`, zero clock slew) and 0.144 ns with the
  specified slew; the routed, extracted record for the same netlist meets
  hold. `adder-ref` misses hold by 0.002 ns on `prog_addr[9]` in the zero-slew
  reading, and misses the OUT release as above, in both `sta-max` and
  `sta-min`. The
  comparison runner therefore exits 1 even when the record and table
  reproduce (`make compare` then returns 2). The table's
  [recorded timing misses](adder-ref-comparison.md#timing-and-power-netlist-estimates-at-100-ns)
  list them all.

### Admission (DR-0006)

- The product's structural no-adder check passes on the repaired
  netlist (no adder cell, no two-word carry, 606 cone ends classified);
  the **baseline is rejected** on the mapped netlist. Of 69 two-word
  carry signatures, 67 involve A and a register and qualify as ADD
  witnesses. The other two involve A and `prog_data`. Gate `_1233_`
  (`xor2_1`) has the conditional signature
  `r6[1] ^ a[1] ^ (r6[0] & a[0])`. The checker finds this pattern with
  other cone inputs fixed and allows inversions. The signature describes
  that restricted cone. The pre-mapping `$add` and 17 incomplete cone
  classifications are supporting diagnostics.
  The checker also rejects the gate-built ripple-adder control in `flow_cpu.py`.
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

Each workload uses the same inputs, port outputs, final A and expected
final Z on both cores. Z indicates a zero result except for `sum1to10`,
where `DEC R6` sets Z when the loop counter reaches zero. Cycles run from
reset to the edge that retires the final OUT. The adderless core uses an
`INC` loop (DR-0001's named replacement, one pass per unit of the addend)
or an XOR/AND/SHL carry-propagation loop. Neither produces the carry-out
flag C.

| Workload | adder-ref | adderless, INC loop | adderless, carry loop |
| --- | --- | --- | --- |
| `poll`: three bytes between ports, no addition | 6 B, 12 cy | 6 B, 12 cy (same source) | |
| `dr0006_cases`: 0xFF+0x01, 0x01+0x02, 0x00+0x00, 0x7F+0x01 | ADD: 24 B, 28 cy. INC: 16 B, 20 cy | 16 B, 20 cy | 40 B, 242 cy |
| `incr5`: a byte plus 5 (zero / nonzero / wraps) | 5 B, 7 cy | 9 B, 31 cy | 15 B, 17 / 17 / 94 cy |
| `byte_sum4`: sum of four port bytes (no wrap / wraps) | 11 B, 16 cy | 26 B, 1,881 / 1,886 cy | 26 B, 116 / 83 cy |
| `sum1to10`: 1 + 2 + … + 10 in a loop | 12 B, 67 cy | 26 B, 452 cy | 26 B, 326 cy |

- **Fixed increments.** Both cores run the same INC program in 16 bytes
  and 20 cycles with identical outputs and final A, Z and C. The explicit
  ADD program loads a register before each sum and takes 24 bytes and
  28 cycles. Choosing INC saves 33% of the bytes and 29% of the cycles
  on either core. The control program (`poll`) also ties.
- **Variable sums and adding five.** Compared with the measured ADD
  programs, the adderless implementations cost 80% to 200% more program
  bytes. The carry loop costs 143% to 1,243% more cycles. The INC loop
  costs 343% to 11,687% more cycles. For 0xFB + 5, the carry loop needs
  eight rounds and 94 cycles, the INC loop takes 31 cycles and ADD takes 7.
  The carry loop finishes sooner than the INC loop on both four-byte
  sums and on `sum1to10`.

The adderless build saves about 2.5% of summed cell area before hold
repair and about 6% of estimated power. The lowest frequency estimates
differ by 0.0005 MHz. The largest cycle penalty comes from the INC loop
on four input bytes.

### What this record does not establish

- Routed area (row 10) or extracted timing (row 8) of the comparison: no
  layout of the baseline exists, and these are pre-layout estimates. The summed cell area is not a placement outline; the fmax
  is not a clock demonstrated to meet setup and hold.
- The baseline as a designer would build it: with INC, DEC and CMP
  restructured onto the adder, or with the adder mapped to `addf`/`addh`
  by hand. The record measures the baseline as DR-0006 defines it.
- A power measurement: 5.9% is OpenROAD's estimate under its default
  activity, with estimate-only parasitics, on the same frequency and
  constraints for both cores.

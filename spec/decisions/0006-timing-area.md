# DR-0006 — Timing and area

- **Status:** RATIFIED
- **Decides:** the cell library and voltage, the clock target and corners,
  the core area bound, and the with-adder comparison plan (name, method,
  metrics — not the measurement itself).
- **Owns table rows:** target-table rows 7 (supply), 8 (clock), 10 (area),
  11 (with-adder comparison).
- **Supersedes:** the DRAFT "Supply 5 V (stretch 3.3 V and 5 V)", "Clock
  ≥ 10 MHz at 5 V (stretch ≥ 25 MHz)" and "AREA ≤ 0.05 mm² (stretch
  ≤ 0.03 mm²)" rows (supply stretch narrowed to what the library actually
  publishes; clock and area kept with verification methods attached).

## Cell library (the 7-track 5 V claim, confirmed)

The Curator flagged this as unverified; it is now verified against the PDK:

- The gf180mcu PDK ships exactly **two** standard-cell libraries:
  `gf180mcu_fd_sc_mcu7t5v0` (7-track, 5 V nominal) and
  `gf180mcu_fd_sc_mcu9t5v0` (9-track, 5 V nominal). There is no 3.3 V
  library and no 3.3 V track variant.
- **This design uses `gf180mcu_fd_sc_mcu7t5v0`** — the smaller track height
  is the proposed area trade. Timing and area require the checks below.
- Site: `GF018hv5v_mcu_sc7`; cell height 3.92 µm (7 tracks). Process:
  GlobalFoundries 180 nm MCU (0.18 µm), high-voltage 5 V option.

## Corners (what the library actually publishes)

The 7t5v0 library's `liberty/` directory publishes, per corner family
(fetched 2026-11-19, `main` @ `43beb45e4d32`):

| Family | Files (temp/voltage) |
|---|---|
| slow (`ss`) | n40 °C and 125 °C at 1.62 V / 3.00 V / **4.50 V** |
| typical (`tt`) | 25 °C at 1.80 V / 3.30 V / **5.00 V** |
| fast (`ff`) | n40 °C and 125 °C at 1.98 V / 3.60 V / **5.50 V** |

The three voltage families are the same cell set characterized at 1.8 V,
3.3 V and 5.0 V corners; 5.0 V is the family this design signs off in.

The nominal implementation view is `tt_025C_5v00`. Sign-off uses all
five published 5 V family views:

| Process and voltage | Liberty suffixes |
|---|---|
| SS, 4.50 V | `ss_n40C_4v50`, `ss_125C_4v50` |
| TT, 5.00 V | `tt_025C_5v00` |
| FF, 5.50 V | `ff_n40C_5v50`, `ff_125C_5v50` |

Row 7 targets nominal 5 V supply on this library. The optional 3.30 V
analysis repeats the same checks at SS (−40/125 °C, 3.00 V), TT (25 °C,
3.30 V) and FF (−40/125 °C, 3.60 V). This is a portability analysis;
silicon operation at 3.3 V is outside the target.

## Clock (row 8)

The target is at least 10 MHz (100 ns), with a 6 MHz fallback and 25 MHz stretch
(40 ns). For each claimed rate, run both setup and hold STA on the routed
CPU across **every** view in the matrix. Use extracted interconnect,
propagated clocks, clock uncertainty and constrained input/output timing.
Archive SDC, extraction conditions, Liberty files/revisions, exceptions,
endpoint coverage, worst slack, path and corner separately for setup and
hold. Require nonnegative slack in both analyses at every applicable
view, with no unexplained unconstrained paths. Constrain the IRQ
synchronizer as a CDC crossing at its first stage; time its second stage.
Gate-level simulation must also pass the DR-0005 programs at the claimed
period.

For a reproducible core-boundary reference, use the following electrical
budgets at every claimed frequency and voltage view. These are chosen
integration constraints for the CPU sign-off experiment.

| Quantity | Minimum | Maximum |
|---|---|---|
| External capacitive load per output pin (`prog_addr`, `select`, `strobe`, `ack`, `halt`, and each `data` bit in drive mode) | 10 fF | 50 fF |
| Rise and fall transition time at each input pin (including `prog_data`, externally driven `data`, IRQ, clock and reset) | 0.10 ns | 1.00 ns |
| External ROM plus interconnect delay | 1 ns (first address change to earliest data change) | T/2 (valid address to settled data) |

Use a 50% duty clock and 0.5 ns clock uncertainty for setup and hold,
with timing referenced to the rising edges at the CPU clock pin. Model
the external load in addition to extracted on-core parasitics. Run setup
and hold with both load endpoints and both slew endpoints at each view
(four electrical combinations). Use min/max extracted delays for the
applicable checks. Convert the table's units to the resolved Liberty/SDC
units and archive the actual load, transition, uncertainty and delay
constraints with each report. Physical integration must meet these
assumptions or be analyzed with its own boundary conditions.

The 2 KiB program ROM is external to the placement boundary, but its
round trip is on the instruction path. Allocate at most T/4 from the
launch edge to valid `prog_addr` at the core pins and T/2 from there
through the ROM and interconnect to valid `prog_data`. This leaves T/4
for decode and capture before the closing edge. Require at least 1 ns data
hold after that edge. For STA use an external ROM round-trip envelope
at `prog_data` of 1 ns minimum and 3T/4 maximum after the launch edge,
including the allocated CPU address-launch time in the maximum. The
1 ns lower bound assumes zero minimum CPU address-launch delay and
requires the ROM/interconnect to preserve old data for at least 1 ns
from the first address change. Check address-output delay separately
against its T/4 budget. Account for clock uncertainty within the
allocated capture budgets.

For the IN cycle-1 path, divide that remaining T/4 into at most T/8
from valid `prog_data` to the settled one-hot `select[7:0]` at the core
pins and T/8 for the select setup required by DR-0003. At 25 MHz the
successive budgets are 10 ns (address), 20 ns (ROM and interconnect),
5 ns (decode and select output), and 5 ns (select setup). Model the
maximum and minimum external ROM delays and constrain the select outputs
for T/8 setup and 1 ns hold relative to the closing edge of cycle 1.
Check the full round trip and the select hold requirement through the
closing edge of cycle 2, including the transition to a different port
on consecutive INs.

Constrain all eight OUT strobes and the driven data for T/4 setup and
1 ns hold at the external write edge. Check earliest deassertion as well
as latest assertion. For vectored ACK, constrain the routed clock-to-ACK
pin path to T/8 and include the controller's 5T/8 maximum response from
that pin back to the CPU data pins. Use T/2 as the earliest controller
drive and 3T/4 as the latest valid input relative to the ACK launch edge.
Time the vector input through its capture register at the next rising
edge, including the 1 ns external hold. Report the ACK output path and
vector capture path at every claimed clock and view, with uncertainty
inside the budgets. Exercise these limits and bus release in the DR-0003
routed tests.
A memory or peripheral missing these budgets needs a lower validated
clock or a different interface decision.

## Area (row 10)

Measure the **routed CPU placement core outline** (width × height). Include
CPU cells, register and stack muxes, control, CTS and timing repairs,
physical-only cells and whitespace within that outline. Exclude pads and
the integrator's program ROM. The fetch interface and its CPU-side logic
are inside. Report the memory boundary with every measurement. At
16,384 bits, even the storage flops alone for a flop-based program memory
would be about 1.04 mm² at the cited DFF size. The bound cannot describe
a complete chip with unspecified program storage.

Target ≤0.05 mm², fallback ≤0.08 mm², stretch ≤0.03 mm². At 70%
utilization the target allows 35,000 µm² of cells. DR-0002 accounts for
181 state bits before sequencing, about 11,523 µm² in plain DFF
equivalents. The remaining ~23,477 µm² must cover reset and enable costs,
muxes, decode, I/O, clock buffers, timing fixes and physical cells.
This arithmetic sets a design budget. Only a klt measurement of the
DRC-clean, LVS-matched CPU layout, archived with its core dimensions in
`measurements/`, can establish the achieved area.

## With-adder comparison (row 11) — the plan, not the measurement

The charter asks the repo to measure **what leaving the adder out buys**.
This record fixes the experiment so the eventual number means something;
making the measurement is out of scope here (target-table row 11, stretch
column).

- **Baseline (`adder-ref`):** a variant of this CPU differing in exactly
  one ISA feature — it adds `ADD A,r` (semantics: `A ← A + r` mod 256,
  C ← carry-out, Z ← result==0, one cycle). **Encoding source, stated exactly:** DR-0001's class
  `01` has **no** reserved encodings — all eight `ooo` values are defined
  (INC, DEC, AND, OR, XOR, CMP, SHL, SHR) — so the baseline cannot take an
  encoding from reserved space. It takes the class-`01` encodings whose
  `rrr` field DR-0001's hardware ignores, the `SHL`-slot aliases
  `01 110 rrr` with `rrr ≠ 000` (7 encodings), and defines `ADD A,r`
  there for `r` ∈ R0–R6. Those encodings are **aliases of defined
  instructions, not reserved encodings**: adopting them means the baseline
  demotes the ignored-field alias behavior — in the baseline, `SHL` keeps
  only its assembler-emitted `rrr = 000` encoding — and `ADD A,A` (the
  `rrr = 000` operand value) does not exist; the adderless design keeps
  the aliases, and no *reserved* encoding of DR-0001 is promoted. No other
  change: same registers, I/O, interrupt model, cycle targets. Its
  incrementer/decrementer/comparator may collapse onto the
  adder where the synthesis tool chooses; the `addf`/`addh` netlist
  exclusion of DR-0001 **does not apply** to the baseline.
- **Admission:** require both builds to pass the shared functional tests.
  Apply all row-4 checks to the adderless build. For `adder-ref` replace
  only incompatible row-4 checks and the
  associated assembler, simulator, RTL and netlist expectations. Allow
  ADD and its two-word adder; continue to reject SUB and reserved opcodes.
  For all seven raw aliases verify SHL on the adderless CPU and ADD with
  the encoded R0–R6 on the reference. Check 0xFF + 0x01 → 0x00
  (C=1, Z=1) and 0x01 + 0x02 → 0x03 (C=0, Z=0).
  Canonical SHL remains SHL on both. Use canonical encodings in common
  programs and run each variant against its own cycle reference.
- **Method:** use the same external ROM timing and image for shared
  workloads, same library revision, tool versions, floorplanning policy,
  utilization, seed, constraints, extraction and five-view sign-off
  matrix. Record any physical target missed by either variant. A miss
  remains evidence and must not be tuned away for just one build.
- **Metrics (adderless minus adder-ref):** report row-10 core outline
  area, standard-cell count and cell-type histogram. Report each build's
  maximum clock meeting setup and hold across the entire matrix under
  the same interface budgets, and identify its limiting view and path.
- **Interpretation:** report the signed area delta in µm² and as a
  percentage of the reference core outline area. Negative Δarea means
  the adderless outline is smaller, zero means equal, and positive
  means larger for the recorded builds. Report the signed timing and
  cell-count deltas alongside it. The quantitative deltas and their
  recorded build conditions are the conclusion of the experiment.
  Preserve all results in the append-only `measurements/` records.
- **When:** after the functional suites and physical checks have run on
  both builds with the above variant-specific admission rules. Preserve
  measured deltas and distinguish them from a claim of target closure.

## Evidence

- Library identity, corner files, and cell sizes:
  `google/globalfoundries-pdk-libs-gf180mcu_fd_sc_mcu7t5v0` — `liberty/`
  directory listing (corner files named above), `cells/<cell>/…_1.lef`
  (sizes), fetched 2026-11-19 from `main` @ `43beb45e4d32` —
  <https://github.com/google/globalfoundries-pdk-libs-gf180mcu_fd_sc_mcu7t5v0/tree/43beb45e4d32/liberty>
- Two-library fact (7t5v0 and 9t5v0 only, both 5 V): `efabless/gf180mcu-pdk`,
  `libraries/` listing, fetched 2026-11-19 from `main` @ `ff2a6056a2e6` —
  <https://github.com/efabless/gf180mcu-pdk>
- Metal stack options (2LM–5LM + 1TM tech LEFs ship with the 7-track
  library's `tech/` directory, same source as above): routing layer choice
  is a flow-stage decision, not fixed by this record.

## Verification method

Maps to target-table rows 7, 8, 10, 11.

1. Record the CPU flow's resolved PDK revision, cell library, site, LEF
   and Liberty inputs. Verify mapped masters and rows use the specified
   7-track library/site. Verify VDD/VSS connectivity using the power,
   LVS and ERC gates in `flow/README.md`.
2. Archive the extracted setup/hold reports and coverage for all five
   5 V views, and the gate-level agreement results.
3. Archive the measured DRC-clean, LVS-matched core outline under
   `measurements/` and compare against row 10 on the stated boundary.
4. Record both variants' metrics and flow commit hashes side by side.
5. If pursued, archive the separate five-view 3.30 V analysis.

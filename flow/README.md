# flow

Synthesis and place-and-route recipes (Yosys, OpenROAD), driven through klt.

## Structural power delivery (T1 item 11)

**Every `klt place-and-route` request in this directory carries a `power`
block, and every digital claim built on one is gated on three reads, not
one.** Without `request.power`, `klt place-and-route` still reaches
`target_stage: "route"` and reports `status: "ok"` having run no `tapcell`,
no `global_connect`, no `pdngen` and no filler placement — the routed DEF
has no `SPECIALNETS` section at all, and gate-level LVS still reports
`match`, because a signal-only compare has nothing to say about power. That
is the exact shape `sky130-fpga#41` and `sky130-usb2-phy#59` shipped with.

**`power.row_rail.emitted: true` in a response is not evidence of a PDN
either.** It is a `sky130_fd_sc_hd`-only routing-obstruction fallback
(klayout-tools issue #1442): a real, drawn row-rail shape that keeps the
router from treating a standard cell's own `VPWR`/`VGND` rail as open space
even when `request.power` was omitted entirely. It draws no strap grid, runs
no `tapcell`, and inserts no filler — `emitted: true` only means the
fallback fired, never that a PDN exists.

The three gates, and where each is read:

1. **`power.pdn: true`** in the P&R response, with a named tapcell master.
2. **`power_connectivity.status: "match"`** in a `klt lvs` response — which
   requires `reference.form: "gate-level-verilog"`, the only reference form
   for which `klt lvs` runs the power/ground half of the compare at all.
   Gate on **both** `status` and `power_connectivity.status`; the exit code
   reflects the signal verdict only.
3. **A `klt erc` supply read** declaring `power_net`/`ground_net` as
   `"kind": "supply"` over every strap layer, reporting one electrical
   island per supply and zero `missing_tie`.

The CPU starter [`request-par.json`](request-par.json) selects the
7-track `gf180mcu_fd_sc_mcu7t5v0` library, the `tt_025C_5v00` corner and
the `GF018hv5v_mcu_sc7` site. Its `power` block uses the 7-track PDN
strap geometry. The Metal1 followpins rail is 0.60 µm wide on the
3.92 µm row pitch, matching the library's LEF abutment rails and site
height. Fill in the `<!-- FILL: ... -->` markers for the netlist,
top-level module, floorplan, IO layers and clock port once synthesis is
wired up. The starter retains the `ongrid`, `split_cuts` and default
100 µm tap pitch settings implicated in the smoke DRC failure below.
Gate 1 and DRC for the CPU starter are pending CPU implementation.
Gates 2 and 3 require a routed CPU layout with a `klt lvs` request using
`reference.form: "gate-level-verilog"` and `options.power_connectivity`,
and a `klt erc` supply spec.

## CPU flow (issues #81, #85)

`make flow-cpu` runs `flow/flow_cpu.py`: the CPU core through synthesis,
a hold repair of the mapped netlist, the DR-0001 structural no-adder
check (with a CPU control), the mapped CPU suite and the mapped agreement
suite (each with its mutant control) and the five-view DR-0003/0006 timing
estimates, from the committed requests, writing or checking one record
per step under `evidence/`. `make flow-cpu-write` regenerates them.
Needs the pinned venv, `yosys`, `openroad` and `iverilog` on `PATH` and
an installed gf180mcu PDK (`--pdk gf180mcuC`), like the smoke flow.

| Step | Request | Command | Evidence | Gate |
| --- | --- | --- | --- | --- |
| `synth` | `request-synth-cpu.json` | `klt synthesize` | `evidence/cpu-synth.json` | `status: "ok"`, no structural finding, `addf`/`addh` excluded by `constraints.dont_use` and absent from the netlist |
| `elaborate` | — | `yosys ... proc; write_json` | `evidence/cpu-elaborate.json` | the pre-mapping check's input |
| `hold` | generated (`sdc()`, 0.01 pF / 0.1 ns) | OpenROAD buffers `data_oe` once, then runs `repair_timing -hold` at each of the five views | `evidence/cpu-hold.json` | every view ran and reports no hold violator after its repair |
| `noadder` | — | `tools/check_no_adder.py` on the repaired netlist | `evidence/cpu-noadder.json` | exit 0: no word arithmetic before mapping, no adder cell, no two-word carry signature, every cone classified |
| `control` | generated from `rtl/adderless_core.v` | `klt synthesize`, then the same check | `evidence/cpu-control.json` | the control (INC computing `A + rs` with a gate-built ripple adder, zero adder cells) is rejected for a carry signature `x[k] ^ y[k] ^ (x[j] & y[j])` between A and a register |
| `sim` | generated | `klt functional-verification` (`test_cpu`, then `test_agreement`) | `verification/evidence/cpu-mapped.json`, `cpu-mapped-agreement.json` | all 35 tests of `verification/test_cpu.py` and all 26 of `verification/test_agreement.py` pass on the repaired core; its traces agree with the simulator's and reproduce the committed RTL traces |
| `sim_control` | generated, `defines: ADDERLESS_MUTATE` | the same two runs | `verification/evidence/cpu-mapped-control.json`, `cpu-mapped-agreement-control.json` | the mapped mutant fails both branch cycle-table tests on an `AssertionError` naming the cycle table, and every agreement program with a taken conditional branch on a comparator report |
| `sta-max`, `sta-min` | generated | `klt sta` (`verilog` mode) and OpenROAD's falling `data_oe` check on the repaired netlist | `evidence/cpu-sta-max.json`, `cpu-sta-min.json` | all five views present and setup, hold and OUT release slack ≥ 0 at each |

Every record names the RTL and request hashes and the netlist SHA-256
(`netlist_sha256`) of the artifact it consumed. `synth` names the
netlist as synthesized; `hold` names that netlist and the repaired one
(`synth_netlist_sha256`, `netlist_sha256`), and every later step names
the repaired one. Each simulation record names its own netlist (the
mutant's differs), the synthesized netlist its state map was derived
from, its state map and the PDK cell models by SHA-256.

### Boundaries

- **Mapping boundary: `adderless_core`.** `request-synth-cpu.json` names
  both RTL files but synthesizes the core. The wrapper's one line,
  `assign data = data_oe ? data_o : 8'bz`, is a tri-state drive the
  standard-cell view cannot carry: synthesized as top, Yosys connects
  `data` to `data_o` unconditionally and leaves `data_oe` unread
  (klayout-tools issue #11416). The core keeps `data_i`, `data_o` and
  `data_oe` as ports; the structural check and the timing estimates see
  those; every simulation, RTL and mapped, resolves the bus in the RTL
  `adderless_cpu`.
- **Hold-repair boundary: the `hold` step.** DR-0006 asks 1 ns of hold
  on every output pin under 0.5 ns of uncertainty, 1.5 ns at the pin,
  and a bare `gf180mcu_fd_sc_mcu7t5v0` flip-flop launches in 0.4-1.0 ns:
  no RTL change holds a pin that is a register output. The first view
  inserts four buffers on `data_oe` to meet both hold and release. Then
  `openroad repair_timing -hold -hold_margin 0.0` runs once per view,
  worst view first, each run reading the previous netlist, under the
  same constraints the `sta` step times against (`sdc()` and the falling
  `data_oe` deadline). The repair uses the minimum load and transition
  for the fastest launch, with no placement or wire parasitics. The
  `hold` record lists each view's violators before and after, the buffers
  inserted and the area change during `repair_timing` alone. The structural
  check, both simulations and the timing estimates read the repaired
  netlist. The runner keeps every generated path inside the checkout
  for OpenROAD installations that run in a container. OpenROAD
  renames the nets it splits, so each state map is still derived from the
  netlist as synthesized (same flip-flop instances, their names intact)
  and names that netlist's SHA-256.
- **OUT release.** The wrapper drives the bus while `data_oe` is high.
  DR-0003 requires release within 5 ns of capture. The per-port delay in
  `klt sta` applies to both edges, so the runner also times the falling
  edge directly in OpenROAD. The generated `release-<corner>.tcl` in
  each `flow/build/cpu/sta-*` directory uses the same clock, constraints,
  load, transition and final netlist. It adds
  `set_output_delay -max -fall 95 -clock clk [get_ports data_oe]` and
  reports the latest falling path with `report_checks -path_delay max
  -fall_to [get_ports data_oe] -format json`. Each corner records the
  startpoint, endpoint, arrival, required time and slack in
  `data_oe_release_path`. With 0.5 ns uncertainty the falling edge
  must arrive by 4.5 ns, the rising edge by 74.5 ns and both edges
  must hold for 1.5 ns.
- **Simulation boundary: the state map.** The mapped core has no
  architectural registers, only library flip-flops, and Yosys recodes
  `state` to a one-hot register whose bit order is not the RTL's. The
  runner writes `flow/build/cpu/<step>/state-map.json` from the netlist
  as synthesized and the FSM recoding table of that netlist's own Yosys
  log: the flip-flops of `a`, `r0`-`r6`, `pc`, `ir`, `target`, `valid`,
  `sp`, `stack`, the flags and the interrupt state, and `state`'s
  encoding (the latched one-hot port field of #85 is not architectural
  and is listed under `unmapped`). `verification/cpu_bench.py` reads it
  through `ADDERLESS_STATE_MAP`; `test_cpu.py` and `test_agreement.py`
  are the same files for both views. A register write is a load: every
  flip-flop's `D` is forced to its own `Q`, the written ones to the new
  bit, one clock edge, then released (the PDK cell models keep their
  state in UDPs, which VPI cannot write). A missing register in the map
  is BLOCKED, never a pass.
- **Mapped agreement.** The agreement suite runs unchanged on the
  repaired netlist and state map (`verification/README.md`, "Mapped
  CPU suite"): `verification/agreement/rtl_bench.py` reads the state
  register through the bench (`cpu_bench.Bench.state()`), which decodes
  the one-hot register on a mapped core and reads the RTL wire on the
  RTL. The runner writes the simulator's trace files into the step's
  `agreement-traces/` directory, points `ADDERLESS_TRACE_DIR` there, and
  `agreement.traces.verify` checks the mapped core's traces against the
  simulator's and the committed RTL ones, as `tools/agreement.py` does
  for the RTL. The control applies `tools/agreement.py`'s own
  `MUST_FAIL` list and report pattern to the mapped mutant.
- **Cell models.** The simulations compile the PDK's own Verilog models
  (`gf180mcu_fd_sc_mcu7t5v0.v`, `primitives.v`, `-DFUNCTIONAL`, zero
  delay) from the installed `gf180mcuC`; their SHA-256 is in each record.

### What the committed evidence says (klt 0.9.2, Yosys 0.67+post `b8e7da6f`,
OpenROAD 26Q3-1510, Icarus 13.0, open_pdks `f6eeac7d`)

- `synth`: **1147 cells, 33,854.4 µm²**, of which 15,142.5 µm² is
  sequential (224 flip-flops: 144 `dffq_1` without reset, 79 `dffrnq_1`,
  1 `dffsnq_1`); zero `addf`/`addh`; netlist SHA-256 `e62dd099…`. The
  RTL `state` register became a 12-bit one-hot register plus a 4-bit
  binary copy the datapath reads. #85's `port_oh` (below) is the
  8 `dffrnq_1` the sequential area gained over #81's 216 flip-flops.
- `hold`: **PASS.** At `ff_n40C_5v50` with the minimum load and
  transition, 47 endpoints held too little: `prog_addr[10:0]`,
  `data_o[7:0]`, `data_oe`, `ack` and `halt` by 0.29-1.03 ns (a bare
  flip-flop's 0.47-1.2 ns against the 1.5 ns the pin needs),
  `strobe[7:0]` and `select[7:0]` by 0.01-0.22 ns, and eight register
  endpoints (`target[0..8]`, two state bits) by up to 0.17 ns. The
  four `data_oe` buffers leave 46 endpoints for `repair_timing -hold`,
  which inserts **49 `dlyc_1`** and reports **+7.9 %** area for that
  step. All 53 buffers add 2,988 µm² by the typical library cell areas,
  bringing the core to **1,200 cells, 36,842 µm²**. The four slower
  views then show no violator before their own repair, and
  the worst clocked hold path after it is `_1913_/Q -> prog_addr[1]` at
  +0.008 ns. Netlist SHA-256 `81674100…`. That cell area is above the
  35,000 µm² DR-0006 budgets at 70 % utilization; the repair is made
  against zero wire delay, so a placed repair with extracted parasitics
  may need fewer buffers. Row 10 is measured on the routed outline.
- `noadder`: **FAIL, and incomplete.** The pre-mapping check passes (no
  word arithmetic in the elaborated core). On the repaired core: no
  adder cell and **16 two-word carry signatures**. These include opcode
  decode cones, where a parity-shaped decoder can match a sum bit. The
  record lists each signature's sources and gate. Of the cone ends, 330
  are wires (the `pc`/`prog_addr` output bits, clock and reset pins, and
  the hold buffers) and 193 are muxes; **35 cones are incomplete** (the
  register-file write data `_1923_.D`-`_1970_.D` and the like: the mux
  search runs out of budget before it classifies them) and **145 carry
  searches** hit their budget limits. No step word is rebuilt because
  the incrementer's operand is the register-file mux, not a source.
  Each is named in the record's
  `incomplete` with its endpoint and reason. This does not establish
  #3 F2: the flip-flop `D` cones in the inventory carry the `register`
  bit they update, but the datapath cones are not all classified.
- `control`: **PASS** -- the control synthesizes with zero adder cells,
  the same check rejects it, and 66 of its 90 signatures are the inserted
  adder's (A's bits XORed and ANDed with one register's; `r5[1] ^ a[1] ^
  (r5[0] & a[0])` and so on through bit 7, for every register). The 16
  golden signatures and the new decode ones are listed too.
- `sim`: **PASS**, 35 of 35 (`cpu-mapped.json`) and **26 of 26**
  agreement tests on the same netlist (`cpu-mapped-agreement.json`;
  2,053 trace rows compared with the simulator's and the committed RTL
  traces). `sim_control`: **PASS** -- the mapped mutant fails
  `dr0005_taken_jz_table` and `dr0005_conditional_branch_tables` on
  `cycle table differs` (and `dr0005_handler_helper_ret`,
  `every_defined_opcode` besides), and fails the same 7 of 26 agreement
  tests the RTL mutant fails, each on a comparator report naming the
  cycle (`cpu-mapped-agreement-control.json`).
- `sta-max` / `sta-min`: **PASS, setup, hold and OUT release ≥ 0 at all ten views**
  (**estimates**: netlist mode, no placement, no extracted parasitics,
  ideal clock; 100 ns clock, 0.5 ns uncertainty, 50 % duty; 50 fF /
  1.0 ns and 10 fF / 0.1 ns output load / input transition; DR-0006
  budgets as `prog_data` input delay 1-75 ns, `data_i` 50-75 ns, `rst_n`
  released at 50 ns, outputs valid at T/4 (`prog_addr`, `halt`), 3T/4
  (`strobe`, `data_o`, `data_oe`), 7T/8 (`select`) and T/8 (`ack`) with
  1 ns hold; `irq` a false path into the first synchronizer stage,
  which is therefore the one unconstrained endpoint). `klt sta` reports
  `fmax` of 10.1-11.0 MHz for its setup constraints. The separate
  release check runs at 10 MHz. Rows 8 and 10 need extracted timing and a measured
  layout; the mixed electrical corners, the 6 MHz fallback and the 25 MHz
  stretch are not run.

### Bus timing before and after #85 (issue #85)

Worst setup and hold slack from `klt sta` per view, in ns, at both
electrical endpoints. The committed `cpu-sta-max.json` and
`cpu-sta-min.json` at `c6ae140d` and this change use the same constraints
and exceptions.

| View | 50 fF / 1.0 ns, before | 10 fF / 0.1 ns, before | 50 fF / 1.0 ns, after | 10 fF / 0.1 ns, after |
| --- | --- | --- | --- | --- |
| `ss_n40C_4v50` | −6.31 / −0.21 | −4.69 / −0.52 | **+4.60 / +0.57** | **+5.72 / +0.57** |
| `ss_125C_4v50` | −9.18 / +0.28 | −6.66 / −0.12 | **+1.23 / +1.04** | **+2.76 / +1.04** |
| `tt_025C_5v00` | −5.26 / −0.51 | −3.82 / −0.76 | **+6.16 / +0.32** | **+7.15 / +0.32** |
| `ff_n40C_5v50` | −3.51 / −0.87 | −2.58 / −1.03 | **+8.34 / +0.01** | **+9.07 / +0.01** |
| `ff_125C_5v50` | −4.81 / −0.62 | −3.48 / −0.85 | **+6.89 / +0.20** | **+7.79 / +0.20** |

**What failed, and against which budget.** Setup: `strobe[7:0]` at every
view, from `prog_data[5]`/`prog_data[4]`, 8 endpoints. DR-0006 gives
the cycle-1 ROM data until 3T/4 (75 ns) and the strobe from 3T/4 before
the write edge (75 ns): the strobe decode's nominal budget is zero, so
the strobe may not be a function of the cycle-1 `prog_data` at all. The
RTL latches the opcode first and decodes `ir[2:0]` in cycle 2, but that
decode shares its gates with the cycle-1 `select` decode of
`prog_data[2:0]`, and synthesis rebuilt a nine-gate
`prog_data -> strobe` path (7.2-9.2 ns of logic after 75 ns). Hold: the
22 register-driven pins `prog_addr[10:0]`, `data_o[7:0]`, `data_oe`,
`ack`, `halt` (0.29-1.03 ns short of the 1.5 ns the pin needs at tt and
the fast and cold views), `strobe`/`select` (0.01-0.22 ns), and eight
register endpoints (up to 0.17 ns).

**The RTL change.** `rtl/adderless_core.v` latches the port field as a
one-hot register, `port_oh`, on the fetch edge beside `ir`, and
`strobe` (cycle 2) and the cycle-2 `select` read it instead of decoding
`ir[2:0]`. The pins behave exactly as before cycle for cycle (the 35
directed tests, the 24 agreement programs and the DR-0005 cycle tables
are unchanged, on the RTL and on the mapped core), and `prog_data` no
longer reaches `strobe`: the `prog_data -> strobe` structural path is
gone, and the limiting setup path became `prog_data[0] -> select[0]`
against the T/8 cycle-1 select budget (12.5 ns, of which the slowest
view spends 11.27 ns at the maximum load and transition), +2.85 ns at
`ss_125C_4v50` before the hold repair. Setup: zero violations at all ten
views from the RTL change alone. Cell count 1130 -> 1147 (+8 flip-flops,
+9 gates), area 33,110.2 -> 33,854.4 µm² (+744 µm²).

**The flow change.** The hold repair above closes the hold side at all
ten views: after it the worst setup slack is +1.23 ns (`prog_data ->
select` at `ss_125C_4v50`, maximum load; the three `dlyc_1` the repair
puts on `prog_data[2:0]` cost 1.2-1.6 ns of that budget at the slow
views) and the worst hold slack +0.008 ns (`_1913_/Q -> prog_addr[1]`
at `ff_n40C_5v50`: the one `dlyc_1` meets the 1.5 ns). The `sta` step
fails `make flow-cpu` on any negative setup, hold or release slack.

**OUT release before and after the buffer change.** At `46703b9` the
generic repair put one `dlyc_1` on `data_oe` (netlist `17193928…`).
That held the pin but delayed release at `ss_125C_4v50` to 5.380 ns at
maximum load and 4.917 ns at minimum load. The new chain from
`_2036_/Q` is `clkbuf_1 → buf_20 → buf_1 → buf_20`. The weaker stages
provide hold delay and the final driver handles the external load and
the strobe fanout. At `ff_n40C_5v50` and minimum load the earliest
transition is 1.532 ns, leaving 0.032 ns of hold slack. At
`ss_125C_4v50` and maximum load the enable falls at 4.293 ns.

Falling `data_oe` slack in ns with 0.5 ns uncertainty. The before columns
come from running the same falling-edge check on the reviewed netlist.

| View | 50 fF / 1.0 ns, before | 10 fF / 0.1 ns, before | 50 fF / 1.0 ns, after | 10 fF / 0.1 ns, after |
| --- | ---: | ---: | ---: | ---: |
| `ss_n40C_4v50` | +0.771 | +1.109 | +1.392 | +1.413 |
| `ss_125C_4v50` | −0.880 | −0.417 | +0.207 | +0.236 |
| `tt_025C_5v00` | +1.657 | +1.924 | +2.108 | +2.125 |
| `ff_n40C_5v50` | +2.773 | +2.946 | +2.957 | +2.968 |
| `ff_125C_5v50` | +2.041 | +2.284 | +2.380 | +2.396 |

**Open miss: `select` across the fetch-to-IN handoff (DR-0003).** The
slack gate does not close the bus timing. DR-0003 requires `select` to
stay one-hot for the addressed port from 12.5 ns before the cycle-1
closing edge through 1 ns after cycle 2, and the repaired netlist does
not. Cycle 1 decodes `prog_data` and cycle 2 reads `port_oh`, with
nothing ordering the two paths at the handoff. A cell-delay gate
simulation of `IN #0` then `NOP` (review of PR #88, netlist
`81674100…`, zero wire delay) saw a transition inside the window at all
ten views; the netlist before this change (`187f6dfa…`) held. At
`ss_125C_4v50`, with edges at 250 and 350 ns:

| Load / input transition | `select` inside 237.5-351 ns (required `0x01`) |
| --- | --- |
| 50 fF / 1.0 ns | `0x00` at 255.918 ns, `0x01` at 258.459 ns |
| 10 fF / 0.1 ns | `0x09` at 254.593 ns, `0x01` at 255.193 ns, `0x00` at 255.200 ns, `0x01` at 257.786 ns |

The sampling edges read the right values, so the cycle traces pass, and
`make flow-cpu` has no pin-transition check that would catch it. Decoding
`ir[2:0]` again for the cycle-2 `select` (keeping `port_oh` for `strobe`)
does not fix it: tried with the same stimulus, `select` still dropped to
`0x00` at all five minimum-load views.

**Wire margin and residual slack misses.** No setup, hold or release
slack miss remains at the ten pre-layout views. These are netlist estimates with zero wire delay: for hold that
is the pessimistic side (every routed wire adds to the repaired paths,
so the placed repair may need fewer buffers), for
setup the optimistic one (the `prog_data -> select` budget has 1.23 ns
left at the slowest view, and its wire, the input pad and the select
output pad come out of that). For OUT release the wire and output-enable
pad delay must fit within the 0.207 ns remaining at the slowest view.
The smallest hold margin is 0.008 ns at `ff_n40C_5v50`. DR-0006 row 8
requires extracted parasitics and a propagated clock for signoff.

**Clock insertion: counted separately, and as zero.** The estimates use
the ideal clock of the existing constraints. With a propagated clock,
insertion latency L to the core's flip-flops adds L to every output
pin's hold and takes L from every output's setup and every input's
hold; it is not available pre-layout and none of it is claimed here.

### Statuses (`flow/flow_cpu.py`)

Same convention as the smoke flow: PASS 0, FAIL 1 (an unmet gate is a
failure in check mode too, even when the committed evidence reproduces),
BLOCKED 2 (a tool missing, no report, a state map that cannot be
derived, a hold repair that did not run at every view, including a timeout,
a missing committed agreement trace, or a timing response missing any setup, hold or release path). `--write` never
replaces committed evidence with a BLOCKED record; it goes to
`flow/build/cpu/blocked-<step>.json`. Check mode also compares the four
`verification/evidence/cpu-mapped*.json` reports, netlist, state-map,
request and cell-model hashes included. `make flow-cpu` currently exits
1 on the structural check.

## Smoke flow (issue #18)

`flow_smoke.py` pushes `rtl/smoke_reg.v` (the 1-bit register from the
verification harness) through the whole implementation path from committed
klt requests, and writes or checks one evidence record per step under
`evidence/`. It is a toolchain exercise: it says nothing about the CPU,
the ISA, any spec content, or the block's target library, site or corner.
Those stay spec decisions (#6).

| Step | Committed request | klt command | Evidence | Gate |
| --- | --- | --- | --- | --- |
| `synth` | `request-synth-smoke.json` | `klt synthesize` | `evidence/synth.json` | none (`status: "ok"`, no structural finding) |
| `par` | `request-par-smoke.json` | `klt place-and-route` to `target_stage: "route"` | `evidence/par.json` | gate 1: `power.pdn: true` with a named tapcell master |
| `drc` | `request-drc-smoke.json` | `klt drc --deck gf180mcu` | `evidence/drc.json` | `status: "clean"` |
| `lvs` | `request-lvs-smoke.json` | `klt lvs`, `reference.form: "gate-level-verilog"`, `options.power_connectivity` | `evidence/lvs.json` | gate 2: `status` and `power_connectivity.status` both `"match"` |
| `erc` | `request-erc-smoke.json` | `klt erc` supply read | `evidence/erc.json` | gate 3: one island per supply, zero `missing_tie`, tie check run |

`request-par-smoke.json` uses the 9-track
`gf180mcu_fd_sc_mcu9t5v0` library, `tt_025C_1v80` corner and
`GF018hv5v_green_sc9` site. Its Metal1 followpins rail is 0.90 µm wide
on the 5.04 µm row pitch, with the same Metal4 and Metal5 strap geometry
as the CPU starter. At `bc49d80`, the smoke request used `ongrid`
and `split_cuts` for Metal1-to-Metal4 and the default 100 µm tap pitch.
That run's `evidence/drc.json` recorded 1,489 violations across nine rules.
The clean smoke rerun kept the five-column limit, dropped `ongrid` and
`split_cuts` to address off-grid and wrong-width vias, and set
`power.tapcell.distance_um` to 10 µm to meet the tap spacing rule. The
gate results below are for this 9-track smoke setup.
[Operator ruling in #23](https://github.com/2AMLogic/gf180-adderless-cpu/issues/23)

The smoke also fills in the starter's design and output settings.

- `utilization_pct: 0.5`. The starter's Metal5 strap needs at least
  94.08 um of core height (klt's own pre-flight), and a one-flop design
  only yields a core that large at a sub-percent target.
- `core_margin_um: 4`, IO layers `Metal3` (horizontal) / `Metal4`
  (vertical): inside klt's `Metal2-Metal5` signal range for this library.
- `clock_port: "clk"`, `clock_period_ns: 30`: an arbitrary constraint so
  the clock exists; `timing_status` is still `"unconstrained"` (the design
  has no register-to-register path and no I/O delays are given), and
  timing is out of scope here.
- `outputs.dir` under `flow/build/` and `portable_paths: true`, so the
  artifacts land at stable, repo-relative paths and the reports carry no
  host path. `flow/build/` is scratch and is cleared at the start of every
  run.

**PDK variant.** The `power` block straps `Metal4` and `Metal5`, which only
the 5-metal-stack gf180mcu variants have; klt's default discovery picks
`gf180mcuA` (3 metals), where `place` dies with `PPL-0051`. The runner
therefore resolves `--pdk gf180mcuC` (a runner argument, set for klt both
as the `--pdk` flag and as `$PDK`), and the requests name it where they
can. `--pdk-variant` applies to `synthesize` and `place-and-route` only;
`drc` and `lvs` run against the `pdk` field committed in their own
requests, which `--pdk-variant` does not rewrite. `--cell-library`,
`--corner` and `--site` are runner arguments too
that default to the committed requests' values; an override is applied to
a copy under `flow/build/effective/`, never to the committed file, and is
recorded in the evidence's `request_overrides`.

### Toolchain pin

`layout/toolchain_pin.py` runs first: it reads `layout/toolchain.json`,
requires `klt --version` to name the pinned klayout-tools version and
every `klt_required_commands` entry to be a subcommand of `klt --help`,
and the run is BLOCKED otherwise. The klt install is the same
`klayout-tools==0.9.2` venv `make smoke` builds (`FV_PINS`); `yosys` and
`openroad` come from the host `PATH` and are recorded in each record's
`flow.engine_versions`, not pinned.

### What the committed evidence says

Every record is klt's own JSON report (artifact paths dropped, the DRC
violation list cut to its first 25 entries with the counts kept) plus a
`flow` block: the claim, the klt argv, the request and RTL sha256, any
override, the verdict, the gate readings and the reasons. On this
toolchain (klt 0.9.2, Yosys 0.67+post, OpenROAD 26Q3-1510, gf180mcuC):

- `synth`: one `gf180mcu_fd_sc_mcu9t5v0__dffrnq_1`.
- `par`: route reached, 0 routing DRC violations, 0 antenna violations,
  `power.pdn: true`, tapcell master `gf180mcu_fd_sc_mcu9t5v0__filltie`,
  `power.placed.status: "complete"` -- **gate 1 met**.
- `lvs`: `status: "match"`, `power_connectivity.status: "match"` --
  **gate 2 met**.
- `erc`: `erc_status: "clean"`, VDD and VSS each one island, the nwell and
  pwell tie checks run with zero findings -- **gate 3 met**.
- `drc`: `status: "clean"`, zero violations. This run supersedes the
  1,489 findings on the earlier via stacks and tap placement. The deck
  checked all nine rules that previously reported violations.
  [DRC coverage](../layout/README.md#drc-of-the-smoke-register)

`make flow-smoke` reproduces the five passing records and exits 0.

### Statuses (`flow/flow_smoke.py`)

Same convention as `make smoke`:

| status | exit | meaning |
| --- | --- | --- |
| PASS | 0 | every step reached a verdict, every gate is met and, in check mode, the committed evidence reproduces |
| FAIL | 1 | a gate is unmet, or the committed evidence does not reproduce (an altered record, a BLOCKED record whose step now runs, other RTL or klt version) |
| BLOCKED | 2 | the pinned toolchain is not what is installed, `yosys`/`openroad` is missing, klt could not produce a report for a step (error exit, no JSON, timeout), or klt reached no verdict (for example a skipped tie check, or an lvs power/ground verdict klt left `unchecked`). Never a pass |

A step whose input step is BLOCKED is recorded BLOCKED as not reached and
the run continues with the steps that do not depend on it. `--write`
records every step as it came out, BLOCKED and FAIL included; a step that
waits on an upstream klayout-tools issue takes `--blocked-issue STEP=URL`
and the link is written into its record. `make` itself exits 2 whenever a
recipe fails; the runner's own exit code is the `flow-smoke: <STATUS>`
line's status.

Check mode re-runs every step and compares the whole scrubbed report and
`flow` block with the committed record. Artifact paths, run ids and klt's
tool-version provenance are excluded, as klt's own `--check --rerun`
excludes them (a tool upgrade that leaves the result untouched is churn,
not drift); that exclusion covers the engine build strings klt itself
reports per step (`engine_version`, `environment.engine_version`). The
klt version is still required to match, and `python3
tools/check_pins.py` keeps the committed records naming the pinned
version. The runner's own `flow.engine_versions` -- the yosys and
openroad build strings recorded from the host PATH -- are not excluded:
check mode compares them verbatim.

A check failure confined to `/flow/engine_versions/yosys` or
`/flow/engine_versions/openroad` means the committed evidence was written
by a differently built engine, not that the physical results drifted.
Compare the build strings recorded in the committed evidence with the
ones your host reports, and rerun on a host whose builds match before
drawing conclusions about the physical results.

### Where it runs, and why not in CI

`make flow-smoke` needs the pinned venv (network once), `yosys` and
`openroad` on `PATH`, and an installed gf180mcu PDK that klt can resolve
(`klt pdk find`). CI runs only the hermetic parts: `tools/test_flow_exits.py`
(a fake klt, no engine, PDK or network) and `tools/check_pins.py`. The
live lane is not a CI job because none of that installs within the job:
OpenROAD has no Ubuntu package (this evidence was produced with the
`openroad/orfs` image pinned by digest), a gf180mcu install is a
multi-gigabyte fetch, and the place-and-route numbers in the evidence are
tied to the OpenROAD build that produced them, so a differently built
runner would report drift that is not evidence drift. Run it on a host
that has those tools; the committed evidence names the builds it came
from.

```
make flow-smoke          # check mode, exit 0 = PASS
make flow-smoke-write    # regenerate flow/evidence/ from this host
make flow-tests          # hermetic exit-code contract tests
python3 tools/check_pins.py   # fast lane: evidence names the pinned toolchain
```

### Bumping the pinned toolchain

Bump `FV_PINS` in the `Makefile` and `klt_install` /
`klt_last_verified_commit` in `layout/toolchain.json` together, appending
the reason to that file's header, then `rm -rf .venv-fv`, `make smoke`
(recreates the venv) and `make flow-smoke-write` to regenerate the flow
evidence (and the verification evidence, see `verification/README.md`).
The pin check BLOCKS a run whose installed klt is not the pinned one, and
`check_pins.py` fails the fast lane while any committed record names
another version.

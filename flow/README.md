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

[`request-par.json`](request-par.json) is the CPU core's request: the
7-track `gf180mcu_fd_sc_mcu7t5v0` library, the `tt_025C_5v00` corner and
the `GF018hv5v_mcu_sc7` site. Its `power` block uses the 7-track PDN
strap geometry; the Metal1 followpins rail is 0.60 µm wide on the
3.92 µm row pitch, matching the library's LEF abutment rails and site
height. The request is filled in ([CPU physical flow](#cpu-physical-flow-issue-86)):
its `ongrid`, `split_cuts` and default tap pitch, the settings implicated
in the smoke DRC failure below, are gone. Gates 2 and 3 read the
`klt lvs` request [`request-lvs-cpu.json`](request-lvs-cpu.json)
(`reference.form: "gate-level-verilog"`, `options.power_connectivity`)
and the `klt erc` supply spec [`request-erc-cpu.json`](request-erc-cpu.json)
once there is a routed CPU layout.

## CPU flow (issues #81, #85)

`make flow-cpu` runs `flow/flow_cpu.py`: the CPU core through synthesis,
a hold repair of the mapped netlist, the DR-0001 structural no-adder
check (with a CPU control), the mapped CPU suite and the mapped agreement
suite (each with its mutant control), the five-view DR-0003/0006 timing
estimates and the mapped select-transition simulation. The flow writes
or checks one record per step under `evidence/`. `make flow-cpu-write` regenerates them.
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
| `select-timing` | generated | OpenROAD select pin STA and cell-delay SDF, then Icarus `tb_select_timing` | `evidence/cpu-select-timing.json` | both load/slew pairs at all five corners, nonnegative select pin slack, zero invalid select transitions in both SDF delay modes |

The synthesis record names the RTL and request hashes and the SHA-256
(`netlist_sha256`) of the mapped artifact. `synth` names the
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
  those. The functional suites resolve the bus in the RTL
  `adderless_cpu`. The select-transition bench connects directly to the core.
- **Hold-repair boundary: the `hold` step.** DR-0006 asks 1 ns of hold
  on every output pin under 0.5 ns of uncertainty, 1.5 ns at the pin,
  and a bare `gf180mcu_fd_sc_mcu7t5v0` flip-flop launches in 0.4-1.0 ns:
  no RTL change holds a pin that is a register output. The first view
  puts two buffers and two inverters (`clkbuf_1 -> buf_20 -> inv_1 ->
  inv_8`) between the output-enable flip-flop and the `data_oe` port,
  leaving the internal loads of the enable on the flip-flop. Then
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
  for the RTL. The mapped and routed runners read their programs directly
  from `agreement.suite.Suite` in manifest order. The RTL and mapped
  controls both use `agreement.control.missed_named_tests` to check that
  each required test failed on a comparator report. The mapped control
  checks the test count first, then the named failures, then counts rows.
- **Cell models.** The functional suites compile the installed PDK's
  `gf180mcu_fd_sc_mcu7t5v0.v` and `primitives.v` with `-DFUNCTIONAL`
  (zero delay). The select-transition bench enables `specify` and runs
  both `-Tmin` and `-Tmax` for each SDF. Icarus ignores SDF `COND` arcs
  and cannot represent the PDK's edge-sensitive combinational `ifnone`
  fallback paths. Before combining delays, the flow matches each SDF
  instance to its name and cell type in the repaired netlist. Only constant
  ties may be absent. For each timed instance it checks the input, output,
  condition and number of occurrences of every IOPATH against the original
  PDK `specify` paths. A missing instance or arc makes the view `BLOCKED`.
  The repaired core has 1,239 timed instances and no tie cells
  (under klt 0.9.2 it also had three ties, the whole of the change in cell
  count at the pin move).

  Each pin pair then gets one unconditional model path. Its SDF delay
  envelope takes the smallest and largest value in **either** column of
  every arc, separately for rising and falling outputs. `-Tmin` and
  `-Tmax` simulate those two extremes. The flow strips zero-delay
  interconnect and runs `vvp -sdf-warn`. An annotation warning other than
  the unsupported timing checks is `BLOCKED`. OpenROAD handles setup and
  hold. The evidence records hashes for the bench, original and simulation
  models, and normalized SDFs. The SDF cannot show a missing lookup table
(OpenROAD writes it as an empty or zero delay), so each view also
requires every delay arc of each used Liberty cell to carry the delay and
slew tables of the transitions it can produce (clear and preset arcs have
  one). Hold repair, setup/hold, OUT release and select timing also reject
  OpenSTA's Liberty read diagnostics. A table with missing values can
  otherwise yield numeric delays even when OpenROAD exits successfully.

### CPU evidence at 10 MHz

The committed run uses klt `1d6a1014936f`, Yosys 0.67+post `b8e7da6f`, OpenROAD
26Q3-1510, Icarus 13.0 and open_pdks `f6eeac7d`. The five DR-0006
views below use the same 100 ns ideal clock, 0.5 ns uncertainty, delays
and exceptions as the baseline at `c6ae140d`, plus one constraint the
baseline lacked: DR-0006's input transition also applies to the clock
pin. `klt sta` cannot set it (it applies the transition to non-clock
inputs only and its ideal clock has zero slew), so each view is measured
twice: by `klt sta`, and by the OpenROAD script that also adds
`set_clock_transition`. The `after` columns below are the second,
in-specification reading. The `before` columns are `klt sta` readings of
the baseline, without clock slew. Slack is in ns.

| View | 50 fF / 1.0 ns before | 10 fF / 0.1 ns before | 50 fF / 1.0 ns after | 10 fF / 0.1 ns after |
| --- | ---: | ---: | ---: | ---: |
| `ss_n40C_4v50` | −6.31 / −0.21 | −4.69 / −0.52 | 0.000 / +0.585 | 0.000 / +0.570 |
| `ss_125C_4v50` | −9.18 / +0.28 | −6.66 / −0.12 | 0.000 / +0.850 | 0.000 / +0.765 |
| `tt_025C_5v00` | −5.26 / −0.51 | −3.82 / −0.76 | 0.000 / +0.332 | 0.000 / +0.316 |
| `ff_n40C_5v50` | −3.51 / −0.87 | −2.58 / −1.03 | 0.000 / −0.023 | 0.000 / −0.144 |
| `ff_125C_5v50` | −4.81 / −0.62 | −3.48 / −0.85 | 0.000 / +0.212 | 0.000 / +0.200 |

**One recorded miss (netlist estimate).** Hold on `_2043_/Q -> data_oe`
at `ff_n40C_5v50` misses by **0.161 ns** (`klt sta`, 10 fF) and 0.144 ns
with the specified 0.1 ns clock slew; at 50 fF / 1.0 ns it misses by
0.144 ns and 0.023 ns. `sta-max` and `sta-min` are both recorded as
`FAIL`. These estimates have no wires and no clock tree. The pin stage's
resized inverters are faster here, and the routed, extracted record, which
DR-0006 row 8 grades, meets hold. Every other reading with the specified
slew meets setup and hold.

The baseline failed setup at all eight `strobe` endpoints. DR-0006
allows the ROM until 75 ns after launch and requires the strobe by 75 ns
in cycle 2. Synthesis had shared the decode of `ir[2:0]` with the decode
of live ROM data, introducing a nine-gate `prog_data -> strobe` path into
a zero-ns budget. A registered one-hot port field (`port_oh`) removes
that path. Before repair, hold misses also affected the 22 directly
registered pins, the strobe and select outputs, and eight register
inputs.

#### IN select

The first repair used a mux to switch `select` from the live decode to
the registered port at the end of fetch. The two legs settled at
different times. The reviewed netlist `81674100…` had dropouts at
all ten electrical views and brief overlapping selects at the five
minimum-load views. Both sampling edges could still read the right port.

The eight mapped `latq_1` latches drive the select vector across both
cycles. They open in the low clock phase and close on the rising edge,
holding the already driven select while the ROM and the sequencer
change. During the second low phase their input is the registered port.
At IN retirement the ROM has already had the full transfer cycle to
settle at the next address. If the next port differs, a per-bit register
disables the old port during the high phase before the latch can present
the new one. The old port stays enabled between same-port reads. Hold
repair delays the retiring-port mask so it meets the capture hold time.

In the aggregate STA reports, OpenSTA reports zero slack on the input
of a latch that borrows time. The select pin report follows that time
through the output path and checks it against the 87.5 ns setup
deadline and 1 ns hold, with uncertainty. Worst select setup slack is
**+4.526 ns** at `ss_125C_4v50`, 50 fF / 1.0 ns. Worst select hold slack
is **+0.128 ns** at `ff_n40C_5v50`, 10 fF / 0.1 ns. The limiting hold
path overall is `_2043_/Q -> data_oe` at −0.144 ns, in the same view (the
miss above).

The mapped bench watches every pin transition from 12.5 ns before the
fetch edge to 1 ns after the read edge. It keeps watching between
consecutive same-port reads and checks that different-port handoffs
select only the departing port, the arriving port, or neither. For
each of 20 simulations it checks 8 isolated reads and all 64 ordered
pairs, for 136 read windows. The ROM stimulus reaches its final byte
75 ns after launch and can change as early as 1 ns after the fetch
edge. The repaired netlist has **zero violations**. As a control, the
same bench on `81674100…` flags 136 violations per maximum-load run
and 264 per minimum-load run, in both SDF modes. That control was run
before the clock slew was added and was not repeated. At the slowest
maximum-load view the isolated port-0 read drops to zero 5.219 ns
after the fetch edge.

#### OUT release

The tables give slack in ns for falling `data_oe`. The 5 ns release
deadline includes 0.5 ns of clock uncertainty, leaving 4.5 ns from
capture to release. The two historical column pairs use different
pin drivers and clock conditions.

- **Single delay cell** (netlist `17193928…` at `46703b9`). One `dlyc_1`
  drove `data_oe`. Both columns use zero clock slew. The 1.0 ns and
  0.1 ns in their headings apply to the non-clock inputs. At
  `ss_125C_4v50` the pin fell 5.380 ns after capture at 50 fF and
  4.917 ns at 10 fF. [Original release measurements](https://github.com/2AMLogic/gf180-adderless-cpu/blob/f9eb7868fb37b9466015627b18aa0b315b01e92d/flow/README.md#L271-L290)
- **Four buffers** (netlist `cbed5bc5…` at `bb03c2c`). The final
  `buf_20` in `clkbuf_1 → buf_20 → buf_1 → buf_20` drove both the pin
  and the strobe gates. Each column applies its listed input slew to the
  clock as well. In the same corner the pin fell at 4.496 ns and
  4.289 ns, respectively. [50 fF record](https://github.com/2AMLogic/gf180-adderless-cpu/blob/bb03c2cf49261a83dc235b006efc88bc58b20e67/flow/evidence/cpu-sta-max.json) · [10 fF record](https://github.com/2AMLogic/gf180-adderless-cpu/blob/bb03c2cf49261a83dc235b006efc88bc58b20e67/flow/evidence/cpu-sta-min.json)

| View | Single delay cell, 50 fF / 1.0 ns | Single delay cell, 10 fF / 0.1 ns | Four buffers, 50 fF / 1.0 ns | Four buffers, 10 fF / 0.1 ns |
| --- | ---: | ---: | ---: | ---: |
| `ss_n40C_4v50` | +0.771 | +1.109 | +1.198 | +1.388 |
| `ss_125C_4v50` | −0.880 | −0.417 | +0.004 | +0.211 |
| `tt_025C_5v00` | +1.657 | +1.924 | +1.954 | +2.104 |
| `ff_n40C_5v50` | +2.773 | +2.946 | +2.835 | +2.950 |
| `ff_125C_5v50` | +2.041 | +2.284 | +2.251 | +2.378 |

In the current hold-repaired netlist (`e24fa808…`), flip-flop
`_2043_/Q` drives `data_oe_int`, which feeds the strobe gates and the
input of `clkbuf_1 → buf_20 → clkinv_8 → clkinv_20`. The final `clkinv_20`
drives only the `data_oe` port. The table uses 1.0 ns clock slew at 50 fF and
0.1 ns at 10 fF. [Hold-repaired netlist](netlists/adderless_core_hold.v) · [50 fF record](evidence/cpu-sta-max.json) · [10 fF record](evidence/cpu-sta-min.json)

| View | 50 fF / 1.0 ns | 10 fF / 0.1 ns |
| --- | ---: | ---: |
| `ss_n40C_4v50` | +1.574 | +1.777 |
| `ss_125C_4v50` | +0.524 | +0.749 |
| `tt_025C_5v00` | +2.246 | +2.405 |
| `ff_n40C_5v50` | +3.023 | +3.144 |
| `ff_125C_5v50` | +2.510 | +2.645 |

#### Area, structure and functional evidence

- At the typical Liberty view, the `c6ae140d` baseline maps to 1,130
  cells (33,110.2 µm²). The new core maps to **1,173 cells, 34,848.8 µm²**
  before hold repair (1,176 cells, 34,875.1 µm² under klt 0.9.2), including 232 flip-flops and eight latches.
  OpenROAD adds 62 delay cells and the four cells of the `data_oe` stage. The
  repaired netlist has **1,239 cells, 38,532.3 µm²**, summed from the same typical
  Liberty view. This exceeds the 35,000 µm² cell budget at 70% utilization.
  DR-0006 measures row 10 on the routed placement outline.
- `noadder`: **PASS** (issue #84). The pre-mapping check passes (no word
  arithmetic in the elaborated core). The mapped core has no adder cell
  and no two-word carry, all 606 cone ends are classified and
  `incomplete` is empty; 8 carry signatures are excluded, each with its
  reason in the record. The check applies DR-0001 rule 3 as a two-word
  rule: a carry signature fails the core only when its operands are bits
  of two data words and its carry is the same lower bit of both, the
  words read from the elaborated design (`state` and `ir[7:3]` are
  control; `ir[2:0]` is data). A sum of one word with a shifted copy of
  itself, or of two fields of one vector that the design never names
  separately, falls outside that test. Exclusions cover gate outputs with
  up to 24 sources; wider outputs are searched exhaustively over the
  quadruples the rule can accept. The checker reads latches both as state
  sources and as transparent D-to-Q gates, and reports latches on more
  than one enable as incomplete.
- `control`: **PASS** -- the inserted ripple adder is rejected, with 82
  two-word carries.
- The RTL and mapped directed suites pass 35/35 tests. The mapped
  agreement suite passes 26/26, including all 24 programs. Both mapped
  branch cycle-table tests detect the branch mutant, and seven mapped
  agreement tests fail on it.

The netlist estimates model zero wire delay and zero clock insertion
latency, so routed timing must be read from the extracted record. `sta-max`
and `sta-min` miss `data_oe` hold at `ff_n40C_5v50`, by up to 0.161 ns
(above).
The listed select and CPU hold margins are estimates for the ideal clock
and netlist. DR-0006 row 8 requires extracted timing with propagated
clocks and all four electrical combinations at each corner.

### Statuses (`flow/flow_cpu.py`)

Same convention as the smoke flow: PASS 0, FAIL 1 (an unmet gate is a
failure in check mode too, even when the committed evidence reproduces),
BLOCKED 2 (a tool missing, no report, a state map that cannot be
derived, a hold repair that did not run at every view, including a timeout,
a missing committed agreement trace, a missing timing path, or an
incomplete cell-delay run or missing Liberty delay table). `--write` never
replaces committed evidence with a BLOCKED record; it goes to
`flow/build/cpu/blocked-<step>.json`. Check mode also compares the four
`verification/evidence/cpu-mapped*.json` reports, netlist, state-map,
request and cell-model hashes included. The comparison leaves out the PDK's
installation time (`pdk.install.synced`); its revision and hashes stay. klt's
per-reading STA `engine_version` is optional: missing and matching compare
alike, and one naming another engine than the run's OpenROAD is BLOCKED (the
same holds for the extracted views and the with-adder comparison). The runner currently
exits 1 for the `sta-max` and `sta-min` hold misses recorded above
(`data_oe`, up to -0.161 ns).
GNU Make reports that as `Error 1` and `make flow-cpu` itself returns **2**,
so a caller branching on `$?` sees 2 for a measured FAIL as well as for
BLOCKED; read the runner's status line or evidence to tell them apart.

## Equivalence of the mapped core and the RTL (issue #109)

`make flow-equiv` runs `flow/flow_equiv.py`: it rebuilds the hold-repaired
`adderless_core` the layout uses, requires its SHA-256 (and the synthesized
netlist's) to be the ones `evidence/cpu-hold.json` names, and proves it
equivalent to the unmutated `rtl/adderless_core.v`. `make flow-equiv-write`
records `evidence/cpu-equiv.json`. Same needs as `flow-cpu` (without
`iverilog`); about 4 minutes, mostly synthesis and hold repair. The record
holds the command, tool versions, assumptions, digests (RTL, both netlists,
cell models, prover), state map, per-category counts and both controls.

**Method** (`tools/equiv.py`). Every flip-flop and latch on both sides is cut
into a free stored value plus its next value, clock, reset and enable; a
flip-flop under reset reads its reset value and an open latch reads D. Each
point is a Yosys `sat -prove` obligation (64 at a time, split if a group is
not proved). Combinational cells are the PDK's `_func` modules; the four
sequential cells are UDP based, which Yosys cannot read, so their semantics
are written in the prover and accepted only for the reviewed functional
wrappers and functional bodies and `primitives.v`. The netlists' top-level
ports must match the RTL's in name, direction and width.

**Why not `klt equiv`.** The pinned klt (`0.10.15.dev589+g1d6a1014936f`)
documents a `yosys-sequential` engine with an FSM encoding map; it has not
been tried on this netlist. A trial of the later `0.10.16.dev285+gf591fef18ab6`
with that engine and map returned `inconclusive`
([klayout-tools #12095](https://github.com/2AMLogic/klayout-tools/issues/12095)).

**State relation.** The flow's state map, plus `port_oh`, `select_keep` and
the `select_latched` latches by net name. `state` is twelve one-hot
flip-flops in the netlist and also a four-bit binary copy
(`state_d[3:0]` registered), both proved as functions of the RTL state.

| Category | Points | What is proved |
| --- | ---: | --- |
| `output` | 38 | every core output bit, for any clock and reset level |
| `next_state` | 216 | the value each register and storage flip-flop captures |
| `fsm_next` | 16 | the one-hot and binary state flip-flops |
| `latch_next`, `latch_enable` | 8, 8 | select latch transparency and retention |
| `reset` | 240 | with `rst_n` low, every element matches from any stored values |
| `clock`, `async_control` | 452, 452 | every flip-flop's clock is `clk`; its reset or set is `!rst_n` or absent |
| `fsm_valid` | 3 | one-hot after reset (S_FETCH) and after every step; the RTL state stays 0 to 11 |

`reset` is the base case and `next_state`, `fsm_next` and `latch_next` the
induction step, so the relation and one-hot validity hold in every state
reachable from reset.

**Assumptions** (also in the record): zero-delay two-valued logic; one clock,
rising-edge flip-flops, the latch open while `clk` or `rst_n` is low; inputs
do not change at a clock edge and are otherwise unconstrained; `rst_n` is not
released at a clock edge; unreset storage (`r0`-`r6`, `stack`) starts with
arbitrary equal contents; every `x` in the elaborated RTL is a free input.
Timing, recovery/removal, metastability and X propagation are outside the
proof, as is the tri-state wrapper (see Boundaries below).

**Controls**, both required to mismatch with a counterexample: the
`ADDERLESS_MUTATE` core, synthesized and hold-repaired the same way, against
the clean RTL (20 failing points, e.g. `pc` and `saved_c`); and the product
netlist with its first `nand2_1` (`_0905_`) replaced by `nor2_1` (61 failing
points, e.g. `select[0]`). A missing mapping, unsupported cell, unresolved or
missing point, or tool failure is `BLOCKED`, never a pass.

**Stale evidence.** `make equiv-current` (run in CI, no tools needed) fails
when the RTL, the netlist digests, the cell-model or state-map digests or the
prover differ from the record, when either file in `netlists/` is not the one
`cpu-hold.json` names, or when the record's counts and failing points do not
support its verdicts. After any of those changes, run
`make flow-equiv-write`. To check a netlist file directly:
`python3 flow/flow_equiv.py --current --netlist <file>`.

## CPU physical flow (issue #86)

`make flow-cpu-par` runs `flow/flow_physical.py`: the hold-repaired CPU
core through place-and-route with its power grid, DRC, gate-level LVS
with its power/ground half, the supply ERC read, a missing-strap supply
control, the DR-0006 row-10 core-outline measurement and the five-view
extracted timing with propagated clocks. The runner reuses
`flow_smoke.py`'s step contract and judges and `flow_cpu.py`'s synthesis,
hold repair and DR-0006 constraints, so the physical evidence comes from
the machinery the smoke flow established and times the netlist the
netlist estimates do. The flow writes or checks one record per step under
`evidence/`; `make flow-cpu-par-write` regenerates them. Needs the same
host as `make flow-cpu`.

| Step | Request | Command | Evidence | Gate |
| --- | --- | --- | --- | --- |
| `par` | `request-par.json` | `klt place-and-route` | `evidence/cpu-par.json` | gate 1: `power.pdn: true` with a named tapcell master; the route complete (`route_drc_violation_count` 0, no net without a wire); the netlist is the committed hold repair |
| `drc` | `request-drc-cpu.json` | `klt drc --deck gf180mcu` | `evidence/cpu-drc.json` | `status: "clean"` |
| `lvs` | `request-lvs-cpu.json` | `klt lvs`, `reference.form: "gate-level-verilog"`, `options.power_connectivity` | `evidence/cpu-lvs.json` | gate 2: `status` and `power_connectivity.status` both `"match"` |
| `erc` | `request-erc-cpu.json` | `klt erc` supply read | `evidence/cpu-erc.json` | gate 3: one island per supply, zero `missing_tie`, tie check run |
| `control` | `request-lvs-cpu.json`, on the severed GDS | `klt lvs` | `evidence/cpu-supply-control.json` | the original LVS matches, the control removes at least one VDD stripe, and LVS reports a VDD connectivity error |
| `area` | — | the routed DEF's `DIEAREA` and placement rows | `evidence/cpu-area.json`, `measurements/cpu-core-area-<date>-<digest>.json` | within 0.05 mm², with `par`, `drc` and `lvs` all PASS for an achieved area |
| `sta` | generated: `sdc()` at both loads and both slews | `klt sta` (`def` mode, propagated clock) and an OpenROAD clock-slew pass | `evidence/cpu-sta-extracted.json` | max-RC setup and `data_oe` release and min-RC hold slack ≥ 0 at all 20 views, a complete SPEF annotation and no unexplained unconstrained endpoint |

### Netlist identity

The routed netlist is the `hold` step's output, regenerated on every run
by `klt synthesize` of `request-synth-cpu.json` and
`flow_cpu.hold_repair`. Every record names the synthesized and the
repaired netlist's sha256, and `par` fails when either differs from the
one `flow/evidence/cpu-synth.json` and `cpu-hold.json` name: the
committed functional, structural and timing evidence covers exactly that
netlist, and a route of anything else is not evidence about it.

### Repair targets (issue #107)

The route used to see only the clock, so every input and output path was
repaired (or not) on the netlist, with an ideal clock and no wires.
`request-par.json` now gives place-and-route the DR-0006 I/O delays
(`constraints.input_delays`/`output_delays`), so `repair_design` and
`repair_timing` work on the placed design and, after clock-tree synthesis,
with the propagated clock. These are **repair targets, not budgets**: the
`sta` step still grades `flow_cpu.sdc` unchanged, and no value in `spec/`
moved. `klt place-and-route` repairs at one Liberty view (`tt_025C_5v00`) and
takes no clock uncertainty, output load, input transition or falling-edge
deadline, so the request differs from `sdc()` as follows:

| Field | Value | Stands in for |
| --- | --- | --- |
| `hold_margin_ns` | 0.7 | the 0.5 ns hold uncertainty plus 0.2 ns for wires and the other views |
| `setup_margin_ns` | 0.3 | the gap between the placement estimate and extraction |
| `select[*]` `max_ns` | 16.0 (budget 12.5) | the 50 fF load, 1 ns slew and slow view |
| `data_oe` | `min_ns` 0.0, `max_ns` 98.3 | the falling release deadline; hold buffers on this output only delay the release, since the clock tree's latency already holds it |
| `irq` | omitted | the excepted asynchronous input |

`tools/test_flow_physical.py` checks the request against `sdc()`.

`repair_design` also removes the two buffers of the netlist's `data_oe`
stage and keeps the two inverters, so the pin still has its own stage. The
hold step's last view resizes them to `clkinv_8` and `clkinv_20`
(`OE_RESIZE` in `flow_cpu.py`); place-and-route upsizes the first to
`clkinv_12` and keeps the second. Two more request fields come from trial routes: `library.cts_buffer` is `buf_8` (klt's default is `buf_4`),
which shortens the clock insertion delay, and `seed` is 3. See the miss
below.

### Checks on the routed netlist

The clock tree and repair cells are not in the netlist `flow_cpu.py` checks,
so `flow/routed_checks.py` (run by `make flow-cpu-par`) repeats the structural
no-adder check, the 35 directed tests and the agreement suite on the as-built
`flow/build/par-cpu/adderless_core.v`, whose digest must be the one
`cpu-par.json` records, and writes or checks `evidence/cpu-routed.json`. The
simulations use zero delay. The structural record archives the compact cone
inventory for closed and transparent latches, the operand classifications and
the reason for each excluded carry signature. The no-adder checker treats
non-inverting buffer copies of a latch enable as one enable.

For signoff item 7, `make cpu-routed ROUTED_FLAGS=--from-par` runs the
directed tests with max-RC SDF from the same route.
[Item 7 reproduction and evidence](../verification/README.md#routed-cpu-suite-digital-t1-item-7)

### Power geometry: a decision about the real block

`request-par.json` is the starter filled in: `adderless_core`, the
`hold` netlist under `flow/build/`, 7-track library and site, gf180mcuC,
`Metal3`/`Metal4` pin layers, `clk` at 100 ns, seed 3. Its power block
keeps the starter's 7-track PDN straps (ORFS's
`pdn_grid_strategy_7t_6M.cfg`: a 0.60 µm Metal1 followpin on the 3.92 µm
row pitch, Metal4 straps at 44.8 µm with 0.56 µm spacing, Metal5 straps
at 89.6 µm) and takes the smoke register's DRC-clean revision of #23:

- **No `ongrid`, no `split_cuts`.** The starter carried ORFS's via-stack
  tuning (`-ongrid Metal2 Metal3 Metal4`, `-split_cuts {Metal3 0.128}`)
  for the Metal1-to-Metal4 connect; the smoke's clean rerun dropped both
  to clear off-grid and wrong-width vias. The same deck rules apply to the
  7-track core, and the via stack is the same, so the CPU request drops
  them too. Whether that alone leaves the CPU's own via stacks clean is
  what `drc` measures; the routed core's record is the evidence.
- **`power.tapcell.distance_um: 18`.** The default 100 µm failed the
  smoke's tap-spacing rule; 10 µm passed it, but leaves no room for this
  core's wider cells ([below](#why-it-did-not-route-before-issue-103)).
  18 µm fits the widest cell in the netlist, with 409 `filltie` cells at
  65 % utilization. It is wider than the 15 µm reach of DF.13_MV and
  DF.14_MV, so klt warns and the DRC deck cannot settle the rule
  ([below](#tap-distance)).
  It does not cover every selectable master: `invz_16` (39.2 µm) is wider
  than the 34.72 µm gap. The netlist has none; if a repair pass picked
  one, the pinned klt would stop at `place`. `request.library.dont_use`
  (not set) would rule that out.
- **`constraints.max_fanout: 32`.** Not a power setting, but it is what
  makes the route start: the reset net `rst_n` fans out to 92 pins, and
  without a fanout limit the global router's guide tree for that net
  comes back disconnected, so detailed routing stops with
  `DRT-0206 checkConnectivity` at 65, 70 and 80 % utilization alike.
  With the limit `repair_design` splits it into four buffered nets.
- **Antenna repair at its default.** It was disabled while the route was
  incomplete; the routed core reports 0 antenna violations.

The utilization is **65 %**. It was 70 % until the `data_oe` release and
hold checks were closed together (issue #107,
[trials](data-oe-trials.md)); the lower density costs area. The issue asked for the smallest core that
routes, starting under the 0.05 mm² target. The denser attempts were made
with the illegal 10 µm tap pitch and have not been repeated, so no core can
be called the smallest that routes.

### Supply control

`klt erc` counts **labelled** islands (`nets[].matched_islands`): a
severed net that carries one label still grades clean, and klt's DEF→GDS
merge labels only the top-level pins, so VDD and VSS each carry one. The
control that proves the supply gate can fail is therefore the LVS power
compare, which reads
the layout's VDD/VSS by DEF net name (`def_net_names`, `def_pins`) and
compares them with the gate-level reference. The control deletes the VDD
Metal4 straps from a copy of the routed GDS (the five 4.48 µm vertical
stripes the DEF's VDD `SPECIALNET` names, read back by their x centers)
after the unmodified layout passes signal and power LVS. The control records
how many stripes it removed. It passes when it removes at least one and LVS
reports a power mismatch with a VDD pin split across nets, on an unexpected
net, or unconnected. The Make
targets use the pinned klt interpreter for the KLayout (`pya`) GDS edit.

### Extracted timing

The runner uses the RC models selected by the installed gf180mcuC PDK's
`libs.tech/librelane/config.tcl`. It pairs `rules.openrcx.gf180mcuC.min` and
`.max` with the matching 7-track `__min.tlef` and `__max.tlef`. Each rule
file supplies model index zero. OpenROAD extracts the routed DEF separately
with each model. The evidence records the model and SPEF hashes, constraints,
and readings at all five Liberty corners for each load (10 or 50 fF) and input
slew (0.1 or 1.0 ns). Both the klt STA pass and the OpenROAD clock-slew pass
use the condition's SPEF, propagated clocks and 0.5 ns of uncertainty.
Maximum RC grades setup and the falling `data_oe` release. Minimum RC grades
hold. The release must carry the 4.5 ns budget (5 ns less the uncertainty) and
arrive within it. The OpenROAD pass applies the input slew to every input port, `clk`
included, so the propagated clock starts with it. Missing readings, incomplete
annotation, unconstrained endpoints or a view in which klt observed no clock
sink or network latency block that condition. The one excepted endpoint is the
first IRQ synchronizer stage: the only flip-flop the routed `irq` port drives,
through buffers, whose output drives only the second stage. Each view also
reports the ACK output path, the vector capture path (`data_i` to
`target[7:0]`, located through `cpu-noadder.json`'s register map) and the path
into the second synchronizer stage; a missing one blocks the view. A route whose `par` verdict is
not PASS is still timed for diagnosis, but timing cannot pass on it.
`spef_sha256` identifies the raw file; check mode compares
`spef_content_sha256`, which omits the `*DATE` line. Each view's
`klt_sta.spef_content_hash` must name its own condition's raw file: a view
that does not is BLOCKED, and check mode reports it as drift.

If an installation lacks a required model or tech LEF, its sign-off check
is BLOCKED. The runner also records nominal timing for diagnosis, using the
nominal rules when installed. If OpenRCX rejects a routed DEF because it
contains shorts, the record includes the error and propagated-clock estimates
under `parasitics: "estimate_only"`. A sign-off extraction rejected for a
short is a FAIL. This extraction runs outside klt's built-in 7-track
`post_route_spef` path. [klt extraction tracking issue](https://github.com/2AMLogic/klayout-tools/issues/11676)

### Recording and replay

`--write` publishes each step's verdict and archives every measured outline
with the seven step records that support it. The area record links to its
measurement. Check mode compares the committed results, including BLOCKED
steps, and verifies that measurement. The physical verdict is printed
separately. Evidence drift exits 1, including when the physical verdict is
BLOCKED. With matching evidence, PASS exits 0, FAIL exits 1 and BLOCKED exits 2.

A fresh physical run clears the previous route before synthesizing. It stores
the report or failure in `flow/build/par-cpu/observation.json` together with
the effective request, netlist and artifact hashes, the resolved PDK root and
the hashes of its standard-cell LEF, GDS and Liberty files, RCX models and
KLayout layer map. Each new P&R record publishes the input hashes under
`physical_inputs` and the output hashes under `route_artifacts`, using paths
relative to the PDK and route directory, respectively. Check mode compares
each map present in the committed record, excluding log and stage-metric
hashes. The original BLOCKED record predates both maps. Its netlist hashes,
route trace, stage metrics and outline still have to reproduce.
`--from-par` checks all inputs and artifacts against the saved observation
before comparing committed evidence. Run
`.venv-fv/bin/python flow/flow_physical.py --from-par` to check the
downstream steps again on that route.

This runner and `flow_cpu.py` share the synthesis and hold-repair
directories, so each holds `.cpu-build.lock` (repository root, outside
everything a flow or `make clean` removes) while it runs; the second one waits.
`flow_smoke.py` clears only its own build outputs. A failed `klt pdk find` is BLOCKED (exit 2).

A route timeout stops klt and its engine before sampling partial outputs, and
SIGTERM, SIGHUP or an interrupt stops them before the lock is released.
The record keeps the entire observed violation trace and the start of its
final run of equal counts. Check mode compares the counts up to that point,
the last count, stage metrics and attempted outline. The stop mechanism
and the number of repeated trailing samples can vary with host speed.

### What the committed evidence says

On this toolchain (klt `1d6a1014936f`, Yosys 0.67+post `b8e7da6f`, OpenROAD
26Q3-1510, open_pdks `f6eeac7d` gf180mcuC) **the core routes** (issue
#103) and **extracted timing passes** (issue #107). The row-10 area target
is missed.

| Step | Verdict | Reading |
| --- | --- | --- |
| `par` | PASS | 0 detailed-route violations, no unrouted net, `power.pdn: true`; input netlist `e24fa808…` (1,239 cells), as-built netlist `b4d7ce55…` (1,220 cells), 409 `filltie`, utilization 72.3 %. `status` is `ok_partial` for the skipped `LEF58_EOLENCLOSURE` rules on Via1-Via4 only |
| `drc` | PASS | clean |
| `lvs` | PASS | signal and power connectivity both `match` |
| `erc` | PASS | one island per supply, zero `missing_tie` |
| `control` | PASS | with the VDD Metal4 stripes deleted, LVS reports `power.inconsistent_pin_net` on VDD |
| `area` | FAIL | placement core 242.48 x 239.12 um, **0.057982 mm2**, from a DRC-clean, LVS-matched layout: misses the 0.05 mm2 target, within the 0.08 mm2 fallback, not the stretch |
| `sta` | PASS | extracted min/max RC, propagated clock, all five corners, both loads and both input slews |
| routed checks | PASS | `evidence/cpu-routed.json`: no adder cell or two-word carry, 35 directed and 26 agreement tests pass |

The closest extracted readings:

- **OUT release:** `_2043_/Q` to `data_oe` at `ss_125C_4v50`, maximum RC,
  takes 4.477 ns at 50 fF / 1.0 ns (**+0.023 ns** against 4.5 ns), 4.436 ns
  at 10 fF / 1.0 ns, 4.360 ns at 50 fF / 0.1 ns and 4.319 ns at
  10 fF / 0.1 ns.
- **Hold:** the smallest min-RC slack is **+0.005 ns** at `ff_n40C_5v50`
  (`klt sta`, 10 fF); with the clock slew applied it is +0.019 ns.
- **Setup:** every slack is nonnegative; the smallest is 0.000 ns, on a
  latch path that borrows time.

These margins are small and specific to this placement: a change to the
netlist or request needs a fresh reading.
[`data_oe` trials](data-oe-trials.md) lists the routes screened on the way.

Trial routes that led to the request's I/O delays, on that earlier netlist
(extracted timing, worst slack in ns; "rest" is every other reading). None of
these rows is recorded evidence.

| Repair corner | `data_oe` `max_ns` | seed, utilization | `data_oe` release | rest |
| --- | ---: | --- | ---: | --- |
| `ss_125C_4v50` | 95.0 | 1, 70 % | -0.28 | `irq` -0.16, `select` -2.00 |
| `tt_025C_5v00` | 95.0 | 1, 70 % | -4.00 | `select` -0.85 |
| `ss_125C_4v50` | 95.5 | 1, 70 % | +0.04 | `irq` -0.17, `select` -0.52 |
| `tt_025C_5v00` | 97.3 | 1, 70 % | -0.40 | met |
| `tt_025C_5v00` | 97.8 | 1, 70 % | -0.08 | `prog_data` hold -0.04 |
| `tt_025C_5v00` | 98.3 | 1, 70 % | -0.03 | `data_oe` hold -0.03 |
| `tt_025C_5v00` | 98.3 | 1, 68 % (core 0.054527 mm²) | -0.01 | `prog_data` hold -0.12 |
| `tt_025C_5v00` | 98.3 | 2, 70 % | -0.15 | `data_oe` hold -0.017 |

### Why it did not route before (issue #103)

The request set `power.tapcell.distance_um: 10`, carried over from the
9-track smoke register. That fixes a tap cell every 19.04 um and leaves
17.92 um between two of them, narrower than a `dffrnq_1` (19.04 um) or the
two `buf_20` (34.72 um) that hold repair inserts. The legalizer left 89
cells overlapping (`DPL-0701`). klt 0.9.2 routed that placement anyway and
plateaued at 29 shorts; the pinned klt stops at `place`. At 18 um the gap
is 34.72 um, the placement is legal and the route converges.

### Tap distance

`cpu-par.json` carries klt's warning that the 18 um pitch exceeds the
15 um reach of `comp.tap_distance.nwell.mv.1` and `.psub.mv.1`, so "the
placed design may fail them". `cpu-drc.json` does not settle it: under
`coverage.approximated_rules` both rules select only whole active polygons
that miss the tap reach, so "the check under-reports monotonically and a
violation count of 0 does not establish the DRM DF.13/DF.14
every-point-within-distance form". `drc: clean` is not evidence for them.

`flow/tap_distance.py` (`make flow-cpu-tap`, after `make flow-cpu-par`)
measures the every-point form: the routed DEF's placement filled with the
PDK cell GDS, each diffusion point to the nearest contacted tap of its own
well, straight-line, using the pinned `klt tap-distance`. Straight-line
distance can cross a gap in a concave N-well, so PMOS also has to lie wholly
inside DF.13_MV's well-clipped reach: the contacted taps grown in 0.5 um
steps to 15 um, clipped to N-well after each step, as the pinned klt's deck
constructs it (the deck passes a diffusion that only partly intersects that
reach; this gate does not). Both use KLayout sizing mode 1, which bevels
corners. On a rectangular tap the resulting octagon extends past the
Euclidean offset at its corners and can undercount uncovered area relative
to circular growth. The straight-line verdict and
distances are proven upper bounds, so rounding cannot turn a violation into
a pass. The script hashes the exact bytes it measures and holds the flow's
build lock. It first runs the shared pin check: any other klt is BLOCKED and
the record stands. `evidence/cpu-tap-distance.json` records the klt version
that measured it and, against the
15 um limit, **8.89 um for PMOS (31 N-wells, none untapped) and 8.765 um
for NMOS**, with **0 um2 of PMOS diffusion outside the well-clipped reach**.
Its control removes the 409 `filltie` cells and fails. The
pitch in one row overstates the distance because the taps of neighbouring
rows that share a well are offset. The result holds for this placement
only, not for the 18 um setting in general: re-measure after any new
placement. It reads the DEF placement, not the merged GDS. The cell GDS is
found by `klt pdk find`, as in the physical runner; `--pdk-root` overrides it.

Every routing setting tried on the pinned klt, on netlist `cbed5bc5…`,
70 % utilization, seed 1:

| `tapcell.distance_um` | `route_disable_via_gen` | `route_detailed_iterations` | antenna repair | Violations per iteration |
| ---: | --- | ---: | --- | --- |
| 10 | off | 12 | off (0) | not routed: `place` fails, 89 cells illegal |
| 10 | on | 12 | off (0) | not routed: `place` fails, 89 cells illegal |
| 18 | off | 20 | off (0) | 667, 332, 269, 17, **0** |
| 18 | on | 20 | off (0) | 667, 332, 269, 17, **0** |
| 20 | off | 20 | off (0) | 739, 263, 233, 12, **0** |
| 20 | on | 20 | off (0) | 739, 263, 233, 12, **0** |
| 18 (the clock-only request of #103) | off | unset | default | 667, 332, 269, 17, **0** |

`route_disable_via_gen` changed no count. The 18 um and 20 um probes with
antenna repair off were both DRC-clean and LVS-matched.

The klt 0.9.2 attempts, all at 10 um and so all on placements now known to
be illegal or unchecked: 70 % gave 648, 373, 370, 114, 46, 29, 29; 80 %
still had 45; 65 % and 50 % and seeds 2 and 3 had 43-63 after three
iterations. Without `max_fanout` the route stopped with DRT-0206 on the
reset net. The record of that state is
`measurements/cpu-core-area-2026-12-28.json` and its bundle.

## With-adder comparison (issue #87, DR-0006 row 11)

`make compare` runs `flow/flow_compare.py`: the product core (`adderless`)
and the DR-0006 baseline `adder-ref` ([variants/adder_ref/](../variants/adder_ref/README.md),
the same core with `ADD A,r` on the seven SHL-slot aliases) through the
same steps in one run, from committed requests, with the same library,
mapping boundary (`adderless_core`), tool versions, clock and interface
constraints and mapping settings. The only difference between the two
requests is the product's `addf`/`addh` exclusion, which DR-0006 lifts for
the baseline. The runner checks shared request settings and verifies
each returned PDK and Liberty deck against the installed nominal view.
It rebases the sources into private synthesis requests under
`flow/build/compare/`, leaving `flow/build/synth-cpu` available to `flow-cpu`.

`make compare-write` renders the complete pair before publication.
Check, write and table-only runs share a per-checkout lock across the
build and evidence operations, so a run waits for an active comparison.
Blocked runs leave diagnostics in `flow/build/compare/blocked.json` and
failed admission checks in `failed.json`. A measured timing miss can
still be recorded. Check mode requires both files to reproduce. To
regenerate the table from the record alone, run
`python3 flow/flow_compare.py --table-only`. The full comparison needs
the same hosts as `flow-cpu` and uses KLT's resolved `libs_ref` directory.
The record identifies the PDK by variant and installed version, with
hashes for the nominal Liberty deck and simulation models.

| Step | Request | Command | Gate |
| --- | --- | --- | --- |
| `synth` | `request-synth-cpu.json`, `request-synth-adder-ref.json` | `klt synthesize` | both `status: "ok"`; the product excludes `addf`/`addh` and has no adder cell, the baseline excludes nothing |
| `hold` | generated (`sdc()`, 0.01 pF / 0.1 ns) | OpenROAD, as `flow_cpu.py` runs it | every view ran; remaining hold violators are recorded misses |
| `noadder` | — | `yosys ... proc; write_json`, then `tools/check_no_adder.py` on the repaired netlist | the product passes (exit 0); the baseline is rejected (exit 1) for mapped adder instances or two-word carries involving A and R0–R6. Pre-mapping findings are supporting diagnostics |
| `sim-rtl` | generated | `klt functional-verification` | every expected test runs once and passes on RTL and mapped netlists, with names and statuses recorded; the baseline's traces of the 23 shared programs reproduce the product's committed ones, its ADD programs' traces reproduce `variants/adder_ref/traces/` |
| `control` | generated | the product RTL through `test_adder_ref_cpu` | all eight ADD tests fail and all 33 shared tests pass |
| `sim` | generated | the same suites on the hold-repaired netlists and state maps | both pass, traces as above |
| `sta-max`, `sta-min` | generated | `klt sta` and the OpenROAD clock-slew and falling `data_oe` readings, as `flow_cpu.py` runs them | `sta_verdict` plus all fmax estimates and nominal maximum-load power. A negative slack is a recorded miss for that core |
| `workloads` | — | `variants/adder_ref/workloads.py` | every variant's outputs, A and Z equal the baseline's |

Evidence is `measurements/adder-ref-comparison.json` (per variant: request
and netlist hashes, cell count, cell histogram, summed cell area from the
typical Liberty view, the hold repair's views, the structural check's
findings, the suite results, each view's fmax, setup and hold paths and
slack, power estimate and basis; then the workloads and the deltas) and
`measurements/adder-ref-comparison.md`, the table generated from it.
The hold step's `data_oe` stage was chosen for the product core. On the
baseline, the current estimates miss the OUT release by up to 2.665 ns
(`sta-max` and `sta-min`, the two slow views), so the baseline's pin timing
is a recorded miss and not a like-for-like timing result.
[measurements/README.md](../measurements/README.md) reads them. The
baseline's own structural-check record is a summary (findings, witnesses,
cone classes); the product's full cone inventory stays in
`evidence/cpu-noadder.json` from `flow-cpu`. The select-transition
simulation of `flow-cpu` is not part of the comparison: it is a DR-0003
check of one netlist, not a metric of the ISA feature.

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
requires `klt --version` to name the pinned klayout-tools version or
commit and
every `klt_required_commands` entry to be a subcommand of `klt --help`,
and the run is BLOCKED otherwise. The klt install is the same venv
`make smoke` builds (`FV_PINS`): klayout-tools at commit
`1d6a1014936fddbfec7eaa828c49dd3ea37963bc`, which `klt` reports as
`0.10.15.dev589+g1d6a1014936f`; `yosys` and
`openroad` come from the host `PATH` and are recorded in each record's
`flow.engine_versions`, not pinned.

### What the committed evidence says

Every record is klt's own JSON report (artifact paths dropped, the DRC
violation list cut to its first 25 entries with the counts kept) plus a
`flow` block: the claim, the klt argv, the request and RTL sha256, any
override, the verdict, the gate readings and the reasons. On this
toolchain (klt `1d6a1014936f`, Yosys 0.67+post, OpenROAD 26Q3-1510, gf180mcuC):

- `synth`: one `gf180mcu_fd_sc_mcu9t5v0__dffrnq_1`.
- `par`: route reached with `status: "ok_partial"`, whose only cause is
  that OpenROAD skips the `LEF58_EOLENCLOSURE` rule on Via1-Via4
  (`lef_rule_coverage.skipped`). The gate accepts `ok_partial` for that
  cause alone and lists the rules; `drc` is the separate check of the
  geometry. 0 routing DRC violations, 0 antenna violations,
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
`flow` block with the committed record. Artifact paths, run ids, the LVS
report's per-stage wall-clock `timing`, and klt's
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
A change no release carries yet is pinned as
`klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@<40-hex commit>`
in both places; go back to `klayout-tools==<version>` at the first release
that contains it.
The pin check BLOCKS a run whose installed klt is not the pinned one, and
`check_pins.py` fails the fast lane while any committed record names
another version.

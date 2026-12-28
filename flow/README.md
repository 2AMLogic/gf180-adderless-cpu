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

## CPU flow (issue #81)

`make flow-cpu` runs `flow/flow_cpu.py`: the CPU core through synthesis,
the DR-0001 structural no-adder check (with a CPU control), the mapped
CPU suite (with its mutant control) and the five-view DR-0006 timing
estimates, from the committed requests, writing or checking one record
per step under `evidence/`. `make flow-cpu-write` regenerates them.
Needs the pinned venv, `yosys`, `openroad` and `iverilog` on `PATH` and
an installed gf180mcu PDK (`--pdk gf180mcuC`), like the smoke flow.

| Step | Request | Command | Evidence | Gate |
| --- | --- | --- | --- | --- |
| `synth` | `request-synth-cpu.json` | `klt synthesize` | `evidence/cpu-synth.json` | `status: "ok"`, no structural finding, `addf`/`addh` excluded by `constraints.dont_use` and absent from the netlist |
| `elaborate` | — | `yosys ... proc; write_json` | `evidence/cpu-elaborate.json` | the pre-mapping check's input |
| `noadder` | — | `tools/check_no_adder.py` on the `synth` netlist | `evidence/cpu-noadder.json` | exit 0: no word arithmetic before mapping, no adder cell, no two-word carry signature, every cone classified |
| `control` | generated from `rtl/adderless_core.v` | `klt synthesize`, then the same check | `evidence/cpu-control.json` | the control (INC computing `A + rs` with a gate-built ripple adder, zero adder cells) is rejected for a carry signature `x[k] ^ y[k] ^ (x[j] & y[j])` between A and a register |
| `sim` | generated | `klt functional-verification` | `verification/evidence/cpu-mapped.json` | all 35 tests of `verification/test_cpu.py` pass on the mapped core |
| `sim_control` | generated, `defines: ADDERLESS_MUTATE` | `klt functional-verification` | `verification/evidence/cpu-mapped-control.json` | the mapped mutant fails both branch cycle-table tests on an `AssertionError` naming the cycle table |
| `sta-max`, `sta-min` | generated | `klt sta` (`verilog` mode, five corners) | `evidence/cpu-sta-max.json`, `cpu-sta-min.json` | none: the estimates are recorded |

Every record names the RTL and request hashes and the netlist SHA-256
(`netlist_sha256`) of the artifact it consumed; the structural check,
the control and the timing estimates read the `synth` netlist byte for
byte, and each simulation record names its own netlist (the mutant's
differs), its state map and the PDK cell models by SHA-256.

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
- **Simulation boundary: the state map.** The mapped core has no
  architectural registers, only library flip-flops, and Yosys recodes
  `state` to a one-hot register whose bit order is not the RTL's. The
  runner writes `flow/build/cpu/<step>/state-map.json` from the netlist
  and the FSM recoding table of that netlist's own Yosys log: the
  flip-flops of `a`, `r0`-`r6`, `pc`, `ir`, `target`, `valid`, `sp`,
  `stack`, the flags and the interrupt state, and `state`'s encoding.
  `verification/cpu_bench.py` reads it through `ADDERLESS_STATE_MAP`;
  `test_cpu.py` is the same file for both views. A register write is a
  load: every flip-flop's `D` is forced to its own `Q`, the written
  ones to the new bit, one clock edge, then released (the PDK cell
  models keep their state in UDPs, which VPI cannot write). A missing
  register in the map is BLOCKED, never a pass.
- **Cell models.** The simulations compile the PDK's own Verilog models
  (`gf180mcu_fd_sc_mcu7t5v0.v`, `primitives.v`, `-DFUNCTIONAL`, zero
  delay) from the installed `gf180mcuC`; their SHA-256 is in each record.

### What the committed evidence says (klt 0.9.2, Yosys 0.67+post `b8e7da6f`,
OpenROAD 26Q3-1510, Icarus 13.0, open_pdks `f6eeac7d`)

- `synth`: **1130 cells, 33,110.2 µm²**, of which 14,545.4 µm² is
  sequential (216 flip-flops: 144 `dffq_1` without reset, 71 `dffrnq_1`,
  1 `dffsnq_1`); zero `addf`/`addh`; netlist SHA-256
  `187f6dfa…`. The RTL `state` register became a 12-bit one-hot
  register plus a 4-bit binary copy the datapath reads.
- `noadder`: **PASS** (issue #84). The pre-mapping check passes (no
  word arithmetic in the elaborated core). On the mapped core: no adder
  cell; **no two-word carry**; all 545 cone ends classified (314 wires,
  228 muxes, 3 constants) and `incomplete` empty. The check now applies
  DR-0001 rule 3 as a two-word rule: a carry signature fails the core
  only when its operands are bits of two data words and its carry is the
  same lower bit of both, the words read from the elaborated design
  (`state` and the opcode field `ir[7:3]` are control). The checker
  treats `ir[2:0]` as data because it supplies the high address bits
  for jumps and calls.
  A sum of one word with a shifted copy of itself, such as
  `a + (a << 1)`, falls outside the two-word signature test, as does a
  sum of two fields of one vector that the design never names
  separately.
  The record lists **7 excluded signatures**, each with its
  reason (`prog_data[5] ^ prog_data[0] ^ (prog_data[1] & prog_data[2])`
  and the like, and `sp[1] ^ sp[0] ^ (ack & ir[6])`: two bits of one
  word, the opcode or the stack index decoded). These exclusions cover
  gate outputs with up to 24 sources. For wider outputs the checker
  skips excluded candidates and searches exhaustively over the
  quadruples the rule can accept. The mux search tries the select that
  splits a leaf off first and reads a
  decode (two branches over the same sources) as a mux, so the 42
  formerly incomplete cones and 148 unproved gate tests are finished.
  The four flip-flops of the FSM recoder's binary state copy
  (`_0010_`-`_0013_`) are no bit of any elaborated word; nothing about
  them excuses a signature, and none was needed. No step word is
  rebuilt (`step_words` is empty): the step leaves sit inside the
  register-file and PC mux trees, whose ends are muxes.
  This establishes #3 F2 for the mapped core: every flip-flop `D` cone
  for an architectural register carries the `register` bit it updates,
  and all of them are classified (the four recoder copy cones,
  `_2018_.D`-`_2021_.D`, carry no `register`).
- `control`: **PASS** -- the control synthesizes with zero adder cells,
  the same check rejects it, and all **82 two-word carries** are the
  inserted adder's: A's bits XORed with one register's and ANDed with
  the same register's lower bits (`r5[1] ^ a[1] ^ (r5[0] & a[0])` and so
  on), with a signature for every carry-dependent sum bit 1 to 7 for
  every register `r0`-`r6` (bit 0 is a plain XOR). Its 5 decode
  signatures are set aside by the rule like the golden ones. The mux
  search reaches its budget on 26 control cones.
- `sim`: **PASS**, 35 of 35. `sim_control`: **PASS** -- the mapped
  mutant fails `dr0005_taken_jz_table` and
  `dr0005_conditional_branch_tables` on `cycle table differs`.
- `sta-max` / `sta-min` (**estimates**: netlist mode, no placement, no
  extracted parasitics; 100 ns clock, 0.5 ns uncertainty, ideal clock,
  50 % duty; 50 fF / 1.0 ns and 10 fF / 0.1 ns output load / input
  transition; DR-0006 budgets as `prog_data` input delay 1-75 ns,
  `data_i` 50-75 ns, `rst_n` released at 50 ns, outputs valid at
  T/4 (`prog_addr`, `halt`), 3T/4 (`strobe`, `data_o`, `data_oe`),
  7T/8 (`select`) and T/8 (`ack`) with 1 ns hold; `irq` a false path
  into the first synchronizer stage, which is therefore the one
  unconstrained endpoint): **setup slack -2.6 to -9.2 ns and hold slack
  -0.1 to -1.0 ns at every view**, `fmax` 9.2-9.7 MHz. The limiting
  setup path is the cycle-1 decode `prog_data -> strobe`/`select`
  (output setup, against the 3T/4 ROM envelope); the limiting hold path
  is the `pc` flip-flop to `prog_addr` (output hold, 1 ns required).
  Rows 8 and 10 need extracted timing and a measured layout; the mixed
  electrical corners, the 6 MHz fallback and the 25 MHz stretch are not
  run.

### Statuses (`flow/flow_cpu.py`)

Same convention as the smoke flow: PASS 0, FAIL 1 (an unmet gate is a
failure in check mode too, even when the committed evidence reproduces),
BLOCKED 2 (a tool missing, no report, a state map that cannot be
derived, a timing response without all five views' setup and hold
paths). `--write` never replaces committed evidence with a BLOCKED
record; it goes to `flow/build/cpu/blocked-<step>.json`. Check mode
also compares the two `verification/evidence/cpu-mapped*.json` reports,
netlist, state-map, request and cell-model hashes included. `make flow-cpu` exits 0: every step passes and the committed evidence reproduces.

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

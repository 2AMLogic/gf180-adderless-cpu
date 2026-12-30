# verification

cocotb testbenches. Recorded results are append-only evidence.

## Smoke harness (issue #2)

`rtl/smoke_reg.v` (a 1-bit register) plus one cocotb test prove the
toolchain and the evidence path before any RTL or spec work depends on
them. It claims nothing about the CPU, the ISA, or any spec content, and
nothing here implies an adder or compatibility with any historical part.

`make smoke` is the single command: it builds a throwaway `.venv-fv`
(klayout-tools at the commit `FV_PINS` names + `cocotb==2.1.0`, via `uv`; no
host tool is installed or changed), re-runs the committed klt request under Icarus,
and checks the committed evidence file reproduces (exit 0 = PASS). The
committed evidence records the tool versions, the RTL sha256 and the
verdict; wall-clock fields and absolute paths are excluded from the
comparison.

## Generic vs. block-specific

The harness pattern is copied from [`2AMLogic/gf180-dx7`](https://github.com/2AMLogic/gf180-dx7)
at `69f0464147172f3d4a5506fc2a0c555008d3f36e` (2026-11-19), by pinned
reference — dx7 is not a submodule or a package of this repo. Per file:

| File | Generic or specific |
| --- | --- |
| `Makefile` (`smoke*`, `check-pins`, `FV_PINS`, venv rule) | generic, copied from dx7's FV targets, reduced to the smoke lane |
| `tools/smoke.py` | generic, adapted from dx7's `tools/functional_verification.py`: same statuses, exit codes, evidence writer and compare; no playback, no dev-case grading |
| `tools/check_pins.py` | generic, adapted from dx7's `tools/check_fv_pins.py` |
| `.github/workflows/ci.yml` (smoke job) | generic, from dx7's ci.yml (pinned-simulator build + evidence check), smoke lane only |
| `rtl/smoke_reg.v` | specific to this block: a 1-bit register, toolchain exercise only |
| `verification/test_smoke.py` | specific: one cocotb test for `smoke_reg`, following dx7's cocotb-module pattern |
| `verification/evidence/smoke-request.json` | specific: this block's request, in dx7's committed-request shape |
| `verification/evidence/smoke.json` | specific evidence, written by `tools/smoke.py --write` |
| `verification/evidence/smoke-control.json` | specific evidence: the recorded mutant (negative-control) run |

## Re-run it

```
make smoke            # check mode, exit 0 = PASS
make smoke-control    # live negative control: the mutant must fail
python3 tools/check_pins.py   # fast lane: evidence names the pinned toolchain
```

Needs `uv` and `iverilog`/`vvp` (13.0) on `PATH`, and network access once,
to build `.venv-fv`.

## Statuses (`tools/smoke.py`)

| status | exit | meaning |
| --- | --- | --- |
| PASS | 0 | re-run matches the committed report; every test passed |
| FAIL | 1 | a verdict, count, or recorded environment differs, or a test failed |
| NOT_RUN / BLOCKED | 2 | `klt`, `cocotb`, `iverilog` or the committed report is missing, klt emitted no JSON report, or a `--control` run executed no tests; never reported as a pass |
| STALE | 3 | the committed report names RTL hashes different from the tree |

`--write` (a flag of `tools/smoke.py`, not of the make targets)
regenerates `verification/evidence/smoke.json`; `--control --write`
regenerates `verification/evidence/smoke-control.json`, but only when
the control verdict is OK (see below).

## Negative control

`make smoke-control` runs the same request against the `SMOKE_MUTATE`
build — set through the klt request's `options.source_defines`, which
compiles an inverted capture into `rtl/smoke_reg.v` — and requires the
same smoke test to FAIL there. Without it, a vacuous pass would be
indistinguishable from a working harness. The recorded mutant run is
`verification/evidence/smoke-control.json` (`CONTROL_OK` on the live
run). `--control --write` records only a passing control: a run that
executed no tests (`CONTROL_BLOCKED`) or whose mutant did not fail
(`CONTROL_DEFECT`) is not a control record, so it leaves the committed
`smoke-control.json` byte-identical, prints a `... evidence not written`
line, and still exits nonzero. Recorded results are append-only
evidence; a non-OK control run produces no verdict to record.

## What is committed (`verification/evidence/`)

- `smoke-request.json` — the klt request (top `smoke_reg`, Icarus,
  pinned seed).
- `smoke.json` — the klt envelope with the per-test verdict plus
  `provenance`: sha256 of `rtl/smoke_reg.v`, sha256 of the request, the
  `klt --version` string, the cocotb version, and what the run copied
  from dx7.
- `smoke-control.json` — the same envelope for the mutant build,
  reporting `fail`.

## Bumping the pinned toolchain

`Makefile`'s `FV_PINS` and the committed evidence must move together:
the re-run compares `provenance` (including `klt_version`, the stripped
stdout of `klt --version`) and the recorded environment (including
`cocotb_version`) verbatim, so a bump without a regeneration turns this
lane FAIL-on-provenance at the next check. The recurrence guard
`tools/check_pins.py` makes that visible at bump time, in the fast lane.
When it fails:

1. bump `FV_PINS` in the `Makefile`;
2. regenerate: `rm -rf .venv-fv` (the make venv rule does not re-run
   while `.venv-fv/bin/klt` exists, so the old-pin venv would silently
   re-record the old versions), then `make smoke` (recreates the venv
   from the new `FV_PINS`; that run shows the provenance mismatch), then
   `python3 tools/smoke.py --venv .venv-fv --write` for the evidence and
   the same with `--control` for the mutant record;
3. the CI workflow's pinned iverilog build (13.0, cached) must move with
   the evidence's `engine_version` — bump both together.

## CPU suite (issue #66)

```
make cpu            # re-run and require evidence/cpu.json to reproduce
make cpu-control    # the mutant core must fail the same suite
make check-rtl      # no-adder source gate and top-level port check
```

`test_cpu.py` holds the directed tests, `cpu_bench.py` the bench (clock,
peripheral, interrupt controller, bus monitor, and the only code that reads
CPU state), and `tb_cpu.v` the ROM and external bus drivers.
`tools/cpu.py` is `tools/smoke.py` pointed at these files, so modes,
statuses, exit codes and write guards are the ones in the table above;
`python3 tools/cpu.py --venv .venv-fv --write` (and `--control --write`)
records the evidence.

The mutant (`ADDERLESS_MUTATE`) makes a taken conditional branch one cycle
short. Its control verdict is OK when the two branch-table tests fail; unlike
the smoke control it does not require every test to fail.

What the record does **not** show: this suite alone is not DR-0005's agreement suite (that is `make agreement`, next section); it is zero-delay RTL simulation, so it
says nothing about DR-0003's routed setup, hold and release limits; the
source gate is not DR-0001's mapped-netlist adder check; and DR-0004's sweeps
over all 256 vectors and every request phase are still to be done.

## Mapped CPU suite (issues #81, #85)

`make flow-cpu` (flow/README.md, "CPU flow") also runs
`verification/test_cpu.py` against the mapped core (the
synthesized `adderless_core` after the flow's hold repair, the PDK's own
functional cell models at zero delay) inside the RTL `adderless_cpu`
wrapper, and records `verification/evidence/cpu-mapped.json` (35 of 35
pass). The mapped `ADDERLESS_MUTATE` netlist is the control:
`cpu-mapped-control.json` records it failing both branch cycle-table
tests on `cycle table differs`. `cpu_bench.py` carries the adaptation:
with `ADDERLESS_STATE_MAP` set, the architectural registers are the
library flip-flops the state map names, a register write is a load
through the flip-flops' `D` pins, and the one-hot `state` register is
decoded. The bus checks (CPU drive in OUT, high-impedance release,
peripheral and interrupt-controller reads, the ownership monitor) run on
the wrapper's `data` exactly as in the RTL suite.

**Mapped agreement.** The same step then runs the agreement suite
(`verification/test_agreement.py`, unchanged) on the same repaired
netlist and the same state map, so the DR-0005 rule -- assembler,
simulator and core agree cycle for cycle -- is enforced on the netlist
the timing estimates time, not only on the RTL. `agreement/rtl_bench.py`
reads every architectural value through the bench, which is what makes
that file view-independent; the runner writes the simulator's trace
files into the step's `agreement-traces/` directory, points
`ADDERLESS_TRACE_DIR` there, and checks the mapped core's traces with
`agreement.traces.verify` as `tools/agreement.py` does for the RTL:
`cpu-mapped-agreement.json` records 26 of 26 passing and 2,053 trace rows
that agree with the simulator's and reproduce the committed RTL traces
under `verification/agreement/traces/`. Its control,
`cpu-mapped-agreement-control.json`, records the mapped mutant failing
the same seven of the 26 tests the RTL mutant fails
(`agreement-control.json`), each on a comparator report naming the
cycle. Both records name the netlist simulated, the netlist the state
map was derived from, the state map, the request and the cell models.

The agreement peripheral model reads the functional select after
the falling edge, when the clock-low select latch is transparent.
The mapped timing bench (`tb_select_timing.v`) checks the full DR-0003
aperture and the gaps between consecutive reads with SDF cell delays.
Its evidence is in [the CPU flow](../flow/README.md#in-select).

## Routed CPU suite (digital T1 item 7)

`make cpu-routed` reproduces the CPU route, extracts max-RC parasitics
and runs every directed test in `test_cpu.py` through `klt functional-verification`.
It checks the result against [cpu-routed.json](evidence/cpu-routed.json).
Use the pinned klt and cocotb, gf180mcuC, Yosys, OpenROAD and Icarus 13.0.
The [physical flow record](../flow/evidence/cpu-par.json) lists the engine builds.
To reuse a completed route, run `make cpu-routed ROUTED_FLAGS=--from-par`.
`make cpu-routed-write` publishes a fresh passing report.

The run checks the routed Verilog and DEF hashes against
`flow/evidence/cpu-par.json` and the date-independent SPEF hash against
the max-RC extraction in `cpu-sta-extracted.json`. OpenROAD writes SDF at
`tt_025C_5v00`, with a propagated 100 ns clock, 50 fF output load and
1 ns input slew. The SPEF reader must report full parasitics for every
driver with a load. The report counts any unloaded outputs separately.
Icarus selects the maximum delay column. The directed
suite uses its combinational ROM and external bus drivers. The report
records each test result, both SDF hashes and the extraction inputs.
Generated netlists, SDF, requests and simulator logs are under
`flow/build/routed-sim/`.

Icarus 13 cannot annotate every load on a vector bit. Yosys splits the
routed core's wires and ports into scalar bits for simulation. The runner
checks each cell type, instance and pin connection against the routed
Verilog, then reconnects the original bus interface. Each routed
source/load pair must appear exactly once in SDF. Renaming port bits keeps
the original rise and fall wire delays. Cell delays use the mapped
select bench's envelope over every characterized path for a pin pair.
The report discloses Icarus's unsupported `TIMINGCHECK` sections.
Extracted STA grades setup and hold separately.

## The adder-ref variant's suites (issue #87)

The with-adder baseline of DR-0006 ([variants/adder_ref/](../variants/adder_ref/README.md))
has its own two cocotb modules, run on its RTL and on its mapped netlist
by `flow/flow_compare.py` (flow/README.md, "With-adder comparison"), not
by the product's runners:

- `test_adder_ref_cpu.py` re-registers the 33 product tests that never
  fetch `0x71`-`0x77` unchanged on the baseline, repeats
  `every_defined_opcode` and `boundary_values` with ADD where DR-0006
  puts it, and adds ADD's own cases.  As a control, the product RTL
  through this module must fail exactly the ADD tests.
- `test_adder_ref_agreement.py` is `test_agreement.py`'s shape on the
  baseline's own assembler and simulator (`agreement_ref.py`): the
  product's 23 canonical programs, whose traces must reproduce the
  committed ones under `agreement/traces/` byte for byte, plus the ADD
  programs of `variants/adder_ref/agreement.json` and their committed
  traces.  The product program `shift_alias` is the one exclusion: it
  patches `0x71`-`0x77`, which are ADD on the baseline.

`ref_bench.py` adds one scoreboard rule to the product benches: on the
baseline, `ADD A,r` reads r, so an ADD of a never-written register is
refused at the same cycle on both sides (DR-0002/0007).  Everything else
-- `cpu_bench.py`, `tb_cpu.v`, `rtl_bench.py`, `agreement/compare.py`,
`agreement/traces.py` -- is the product's, unchanged.

## Agreement suite (issue #68)

```
make agreement          # assembler, simulator and RTL on every program; the
                        # committed traces and report must reproduce (exit 0)
make agreement-control  # the mutant core must fail on a comparator report
make agreement-tests    # hermetic: the comparator's controls, the manifest,
                        # the committed traces, the runner's contract
```

The DR-0005 agreement rule is enforced here;
[agreement/README.md](agreement/README.md) says what runs, what is compared
and what is committed. `tools/agreement.py` is `tools/smoke.py` pointed at
the agreement request, so modes, statuses and exit codes are the ones in
the table above, with one addition: a run that compared no trace row is
BLOCKED, never a pass. `python3 tools/agreement.py --venv .venv-fv --write`
(and `--control --write`) records the evidence.

`make random`, `random-control`, `random-ci` and `random-seed SEED=n` run
the same comparison on seeded random programs (issue #104); see
[agreement/README.md](agreement/README.md#random-programs-issue-104).

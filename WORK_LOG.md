# Work Log

Chronological record of completed work in this repository, maintained by the Guide role.

Entries are grouped by date, newest first. Each entry references the merged PR or closed issue.

<!-- Maintained automatically by the Guide triage agent. Manual edits are fine but may be overwritten. -->

## Archives

## Entries

### 2026-12-31

- **PR #140**: Characterize the routed CPU across all five signoff views
- **Issue #115** (closed): Write the CPU characterization report
- **PR #138**: Grade signoff items 5 and 6 (corner verification, statistical n/a)
- **Issue #114** (closed): Grade corner verification and the statistical item in the signoff manifest
- **PR #137**: Adopt the data_oe route that passes extracted timing
- **Issue #107** (closed): Close the extracted-timing misses on the routed CPU core

### 2026-12-30

- **PR #134**: refactor: drop the unused names argument from carry search
- **Issue #129** (closed): Drop the unused names argument from the no-adder carry search
- **PR #131**: Share the evidence drift comparator between the CPU and smoke flows
- **Issue #122** (closed): Share the evidence drift comparator between the CPU and smoke flows
- **PR #135**: Decouple mapped and routed agreement checks from the RTL CLI
- **Issue #126** (closed): Remove the RTL agreement CLI import from mapped and routed checks
- **PR #133**: Record a data_oe route that passes extracted timing
- **PR #132**: Reuse the smoke JSON reader in the CPU physical flow
- **Issue #121** (closed): Reuse the smoke JSON reader in the CPU physical flow
- **PR #128**: Close the data_oe hold miss and narrow the release miss on the routed CPU
- **PR #127**: Record an inverter-stage data_oe attempt on the routed CPU
- **PR #117**: Prove the mapped processor netlist equivalent to its RTL
- **Issue #109** (closed): Prove the mapped processor netlist equivalent to its RTL
- **PR #125**: Record a data_oe register-split attempt on the routed CPU
- **PR #123**: Record unclosed data_oe timing trials on the routed CPU
- **PR #124**: docs: Guide document maintenance update

- **PR #120**: Repair the routed CPU's timing after placement and CTS
- **PR #119**: Verify the routed CPU with extracted SDF across all 35 directed tests
- **PR #118**: Grade the routed CPU physical evidence in signoff
- **Issue #113** (closed): Re-run the CPU test suite on the routed netlist with SDF timing
- **Issue #112** (closed): Cite layout, DRC, LVS and power-delivery evidence in the signoff manifest

### 2026-12-29

- **PR #106**: Route the CPU core: widen the tap pitch and move the klt pin
- **PR #116**: Add a block manifest and graded signoff baseline for the processor
- **Issue #103** (closed): Clear the 29 Metal1 shorts so the processor core routes, then run its checks
- **Issue #110** (closed): Add a block manifest and a graded signoff baseline for the processor
- **PR #105**: Compare the processor with its simulator on random programs
- **Issue #104** (closed): Compare the processor with its simulator on random programs

### 2026-12-28

- **PR #102**: Share the CPU cocotb request writer across the flow and comparison (#99)
- **PR #101**: Remove unused helpers and names from the CPU flow and testbench
- **PR #98**: Add the CPU physical flow and record the incomplete route
- **PR #97**: Measure what leaving out the adder saves: the same processor with an adder, through the same flow (#87)
- **PR #95**: Share the agreement named-test check between the RTL and mapped controls
- **PR #96**: Derive the CPU flow summary from its evidence verdicts
- **PR #94**: Remove the unused rows_differ helper, SPARE_BIT constant and NOP import
- **PR #88**: Close the pre-layout setup and hold misses of the bus timing (issue #85)
- **Issue #99** (closed): Share the CPU cocotb request writer across the flow and comparison
- **Issue #100** (closed): Remove unused helpers and names from the CPU flow and testbench
- **Issue #86** (closed): Place and route the processor core with its power grid and check DRC, LVS and supplies
- **Issue #87** (closed): Measure what leaving out the adder saves: the same processor with an adder, through the same flow
- **Issue #93** (closed): Share the agreement mutant check between RTL and mapped runs
- **Issue #92** (closed): Derive the CPU flow summary from its evidence verdicts
- **Issue #90** (closed): Remove the unused rows_differ helper, SPARE_BIT constant and NOP import
- **Issue #85** (closed): Close the setup and hold misses of the processor's bus timing before place and route
- **PR #89**: Tell carry logic from opcode decode in the no-adder check and finish every cone (#84)
- **Issue #84** (closed): Make the no-adder check tell carry logic from opcode decode, and finish the cones it leaves open

### 2026-12-27

- **PR #83**: Synthesize the CPU core to gf180mcu cells and run the no-adder check on the mapped netlist
- **Issue #81** (closed): Synthesize the CPU to gf180mcu cells and run the no-adder check on the mapped netlist

### 2026-12-25

- **PR #80**: Add the agreement suite: compare simulator and RTL traces cycle by cycle
- **PR #78**: Add the mapped-netlist no-adder checker and prove it on small circuits
- **PR #77**: spec: DR-0007 — unwritten MOV X,X and the stack index after an empty pop
- **PR #76**: Add the assembler for the ratified instruction set, with cycle-count listings
- **PR #75**: chore: remove the placeholder package.json whose scripts pass vacuously
- **PR #74**: Add CPU core RTL and directed cocotb testbench from the ratified records
- **PR #73**: feat(sim): add the cycle-accurate instruction-level simulator
- **Issue #68** (closed): Add the agreement suite: compare simulator and RTL traces cycle by cycle
- **Issue #67** (closed): Build the mapped-netlist no-adder checker and prove it on small test circuits
- **Issue #72** (closed): Spec is silent on MOV X,X of an unwritten register and on the stack index after an empty pop
- **Issue #64** (closed): Write the assembler for the ratified instruction set, with cycle-count listings
- **Issue #70** (closed): Remove the placeholder package.json whose test and check:ci scripts pass without running anything
- **Issue #57** (closed): PR #6 park record still names closed #9, so WORK_PLAN regeneration can report the wrong hold
- **Issue #66** (closed): Write the CPU core RTL and a directed cocotb testbench from the ratified records
- **Issue #65** (closed): Write the cycle-accurate instruction-level simulator from the ratified records

### 2026-12-24

- **PR #6**: spec: add target table and six decision records, drop README DRAFT
- **Issue #1** (closed): Draft and ratify the target spec

### 2026-12-21

- **PR #58**: refactor: share layout pin validation between CI and flow preflight
- **Issue #56** (closed): Share layout toolchain pin validation between CI and flow preflight
- **PR #55**: chore: run CI fast checks through Make targets, isolate flow tests
- **Issue #52** (closed): Run CI’s three fast checks through their existing Make targets
- **PR #51**: docs: write the roadmap
- **Issue #9** (closed): Ratification of PR #6: which sessions are the two independent reviews, and when does the Status flip land?

### 2026-12-17

- **PR #49**: Bump Repo Skills 0.27.8 -> 0.29.20

### 2026-12-04

- **PR #46**: Install Repo Skills 0.27.8

### 2026-11-24

- **PR #39**: test: consolidate smoke write-guard suite into tools/test_smoke_exits.py
- **Issue #38** (closed): Remove verification/test_smoke_control.py: consolidate duplicate fake-venv smoke tests into tools/test_smoke_exits.py
- **Issue #34** (closed): flow/README.md still tells the real block its starter `power` block needs no per-block edits
- **PR #36**: docs: qualify flow README claim that starter power block needs no edits
- **Issue #23** (closed): flow smoke: DRC gate unmet on smoke_reg (PDN via stacks and tapcell pitch fail klt drc's gf180mcu deck; waits on klayout-tools#7311)
- **PR #32**: fix: clear smoke DRC with standard PDN vias and 10 µm tap spacing

### 2026-11-23

- **Issue #25** (closed): flow smoke: an `unchecked` klt lvs power verdict is recorded FAIL, not BLOCKED
- **PR #29**: fix(flow): grade an unchecked lvs power verdict BLOCKED, not FAIL
- **PR #28**: docs(flow): say check mode compares flow.engine_versions verbatim
- **Issue #26** (closed): flow smoke check mode compares the runner's own engine build strings, so committed evidence cannot reproduce on another worker
- **PR #24**: feat: add the klt implementation-flow smoke for the smoke register
- **Issue #18** (closed): Bring up the implementation flow on the smoke register: synthesize, place-and-route, DRC, LVS and supply ERC through klt, with committed evidence and a pinned toolchain

### 2026-11-22

- **PR #19**: chore(loom): resync installed Loom to v0.20.8 (clears the dispatch hold)

### 2026-11-19

- **Issue #15** (closed): ci: 'Pin-consistency check (fast lane)' runs after the iverilog build, not in the fast lane
- **PR #16**: ci: run pin-consistency check before the simulator build
- **Issue #10** (closed): tools/test_smoke_exits.py is not run by CI
- **PR #12**: ci: run exit-code contract tests in the smoke job's fast lane
- **Issue #11** (closed): smoke.py --control --write overwrites committed control evidence from a run that executed no tests
- **PR #14**: fix: only a passing control rewrites the committed smoke-control evidence
- **PR #8**: fix: smoke harness breakage exits BLOCKED (2), not FAIL (1)
- **Issue #7** (closed): smoke.py: a BLOCKED harness failure exits 1 (FAIL), not 2
- **PR #5**: feat: add smoke verification harness with committed evidence and negative control
- **Issue #2** (closed): Bootstrap the verification harness
- Work log created by the Guide role.

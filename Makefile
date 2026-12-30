.PHONY: smoke smoke-control harness-tests check-pins flow-smoke \
	flow-smoke-write flow-tests check-rtl cpu cpu-control sim-tests asm-tests \
	agreement agreement-control agreement-tests no-adder-tests \
	no-adder-netlists flow-cpu flow-cpu-write flow-cpu-par flow-cpu-par-write \
	flow-equiv flow-equiv-write equiv-current equiv-tests flow-cpu-tap \
	tap-distance-tests cpu-routed cpu-routed-write \
	adder-ref-tests compare compare-write random random-write random-control \
	random-ci random-seed select-bench adder-ref-rtl signoff-check signoff-tests clean

# Smoke verification harness (issue #2).  Pattern copied from
# 2AMLogic/gf180-dx7 @ 69f0464147172f3d4a5506fc2a0c555008d3f36e (its FV
# targets).  Creates a throwaway .venv-fv in this checkout; no host tool
# is installed.  See verification/README.md.
FV_VENV ?= .venv-fv
FV_PINS = "klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@1d6a1014936fddbfec7eaa828c49dd3ea37963bc" "cocotb==2.1.0"

$(FV_VENV)/bin/klt:
	uv venv $(FV_VENV)
	uv pip install --python $(FV_VENV)/bin/python $(FV_PINS)

# Check mode: re-run the committed smoke request and require the
# committed evidence (verification/evidence/smoke.json) to reproduce.
smoke: $(FV_VENV)/bin/klt
	python3 tools/smoke.py --venv $(FV_VENV)

# Negative control: the SMOKE_MUTATE build must fail the same smoke test.
smoke-control: $(FV_VENV)/bin/klt
	python3 tools/smoke.py --venv $(FV_VENV) --control

# CPU suite (issue #66): the directed tests from the ratified records, run
# from the committed request and required to reproduce
# verification/evidence/cpu.json; the control requires the mutant core
# (taken branch one cycle short) to fail the same suite.
cpu: $(FV_VENV)/bin/klt
	python3 tools/cpu.py --venv $(FV_VENV)

cpu-control: $(FV_VENV)/bin/klt
	python3 tools/cpu.py --venv $(FV_VENV) --control

# No word-level arithmetic or magnitude operator in the CPU RTL, and the
# top module's ports are DR-0003's; then the checker's own negative
# controls.  Source text only, stdlib only.
check-rtl:
	python3 -I tools/check_rtl.py
	python3 -I tools/test_check_rtl.py

# Harness regression tests (issues #7, #11 and #56): the smoke runner's
# exit-code contract, its evidence-write guards (a record is only
# overwritten with a valid one), and the pin checker's exit-code
# contract.  Hermetic: fake venvs, a scratch fixture tree and a
# throwaway tree copy; no simulator, cocotb or network needed.
harness-tests:
	python3 -I tools/test_smoke_exits.py
	python3 -I tools/test_check_pins.py

# Implementation-flow smoke (issue #18): synthesis, place-and-route, DRC,
# gate-level LVS and the supply ERC read on rtl/smoke_reg.v, from the
# committed klt requests under flow/, through the same pinned venv.  Check
# mode: re-run and require flow/evidence/ to reproduce.  Needs yosys and
# openroad on PATH and an installed gf180mcu PDK (flow/README.md says
# where this runs and why it is not a CI job).
flow-smoke: $(FV_VENV)/bin/klt
	python3 flow/flow_smoke.py --venv $(FV_VENV)

flow-smoke-write: $(FV_VENV)/bin/klt
	python3 flow/flow_smoke.py --venv $(FV_VENV) --write

# Hermetic exit-code contract tests for flow/flow_smoke.py,
# flow/flow_cpu.py and flow/flow_physical.py: fake klt, yosys and
# openroad, no PDK or network.
flow-tests:
	python3 -I tools/test_flow_exits.py
	python3 -I -B tools/test_flow_cpu.py
	python3 -I -B tools/test_flow_physical.py
	python3 -I -B tools/test_routed_sim.py

# Instruction-level simulator (issue #65): the DR-0005 expected traces,
# conformance, interrupt timing and the negative controls.  Standard
# library only.  See sim/README.md.
sim-tests:
	python3 -I -B -m unittest discover -s sim -t sim

# Assembler (issue #64): every opcode byte and cycle count of DR-0001, the
# DR-0005 images and the rejection cases.  Standard library only.  See
# asm/README.md.
asm-tests:
	python3 -I -B -m unittest discover -s asm -t asm

# Agreement suite (issue #68): the assembler, the simulator and the RTL on
# every program of verification/agreement/suite.json, through the same
# pinned venv.  Check mode: the traces must agree and the committed
# evidence (verification/evidence/agreement.json and
# verification/agreement/traces/) must reproduce.  The control requires
# the mutant core (taken branch one cycle short) to fail every program
# that takes a conditional branch, each on a comparator report.
agreement: $(FV_VENV)/bin/klt
	python3 tools/agreement.py --venv $(FV_VENV)

agreement-control: $(FV_VENV)/bin/klt
	python3 tools/agreement.py --venv $(FV_VENV) --control

# Hermetic tests of the agreement suite's own tools (issue #68): the
# comparator's negative controls on the committed traces, the manifest
# (every opcode byte fetched), the committed traces against the records,
# and the runner's exit-code contract.  Standard library only.
agreement-tests:
	python3 -I -B -m unittest discover -s verification -p "test_agreement_*.py" -t verification
	python3 -I tools/test_agreement_exits.py

# Random programs (issue #104): seeded programs on the simulator and the
# RTL, compared cycle by cycle.  `random` reproduces the committed record of
# all 200 seeds and its coverage table; `random-ci` is the fixed subset CI
# runs, with its mutant control; `random-seed SEED=n` re-runs one seed.
RANDOM_CI_SEEDS ?= 0-19
RANDOM_RUN = python3 tools/random_agreement.py --venv $(FV_VENV)

random: $(FV_VENV)/bin/klt
	$(RANDOM_RUN)

random-write: $(FV_VENV)/bin/klt
	$(RANDOM_RUN) --write

random-control: $(FV_VENV)/bin/klt
	$(RANDOM_RUN) --control

random-ci: $(FV_VENV)/bin/klt
	$(RANDOM_RUN) --seeds $(RANDOM_CI_SEEDS)
	$(RANDOM_RUN) --seeds $(RANDOM_CI_SEEDS) --control

random-seed: $(FV_VENV)/bin/klt
	$(RANDOM_RUN) --seeds $(SEED)

# Single bench sets of the CPU flows (flow/run_bench.py); no evidence written.
select-bench: $(FV_VENV)/bin/klt
	python3 -B flow/run_bench.py select

adder-ref-rtl: $(FV_VENV)/bin/klt
	python3 -B flow/run_bench.py adder-ref

# Signoff baseline (issue #110): the attestations and the graded tier report
# under signoff/ must still follow from the tree; then the check's own failing
# cases.  Pinned klt only; no PDK or simulator.  See signoff/README.md.
signoff-check: $(FV_VENV)/bin/klt
	KLT=$(FV_VENV)/bin/klt python3 signoff/check_signoff.py

signoff-tests: $(FV_VENV)/bin/klt
	KLT=$(FV_VENV)/bin/klt python3 signoff/test_check_signoff.py

# Fast lane: the committed evidence must name the pinned toolchain.
check-pins:
	python3 tools/check_pins.py

clean:
	rm -rf .venv-fv build .klt flow/build flow/.klt
	find . -name __pycache__ -type d -exec rm -rf {} +

# Mapped-netlist no-adder checker (issue #67): hermetic tests on committed
# netlists and cell functions.  Standard library only.
no-adder-tests:
	python3 -I -B tools/test_check_no_adder.py

# Regenerate the test netlists (needs yosys and an installed gf180mcu PDK).
no-adder-netlists: $(FV_VENV)/bin/klt
	python3 -I -B tools/no_adder/generate.py $(FV_VENV)/bin/klt

# CPU implementation flow (issues #81, #85): synthesis of
# rtl/adderless_core.v to the DR-0006 library from
# flow/request-synth-cpu.json, OpenROAD's hold repair of that netlist,
# the DR-0001 structural no-adder check (with a ripple-adder CPU
# control), the mapped CPU suite and the mapped agreement suite (each
# with its mutant control) and the five-view DR-0006 timing estimates,
# gated on setup, hold, OUT release and mapped IN select continuity.
# Check mode: re-run and require flow/evidence/cpu-*.json and verification/evidence/
# cpu-mapped*.json to reproduce.  Needs yosys, openroad and iverilog on
# PATH, the installed gf180mcu PDK and the pinned venv; flow/README.md
# says what each step's verdict means.
flow-cpu: $(FV_VENV)/bin/klt
	python3 flow/flow_cpu.py --venv $(FV_VENV)

flow-cpu-write: $(FV_VENV)/bin/klt
	python3 flow/flow_cpu.py --venv $(FV_VENV) --write

# CPU physical flow (issue #86): the hold-repaired adderless_core through
# place-and-route with its power grid, then DRC, gate-level LVS with power
# connectivity, the supply ERC read, a missing-strap supply control, the
# DR-0006 row-10 core-outline measurement and the five-view extracted
# timing with propagated clocks, from flow/request-par.json and the
# flow/request-*-cpu.json requests.  Check mode: re-run and require
# flow/evidence/cpu-{par,drc,lvs,erc,supply-control,area,sta-extracted}.json
# and measurements/ to reproduce.  Needs the pinned venv, yosys and
# openroad on PATH and the installed gf180mcu PDK; the route step alone
# runs for over an hour when detailed routing does not converge
# (flow/README.md, "CPU physical flow").
# The routed netlist's no-adder, directed and agreement checks
# (flow/routed_checks.py) follow unless the physical run is BLOCKED, and
# the worse of the two exit codes is the target's.
RUN_CPU_PAR = "$(FV_VENV)/bin/python" flow/flow_physical.py --venv "$(FV_VENV)" $(1); \
	status=$$?; [ $$status -ge 2 ] && exit $$status; \
	"$(FV_VENV)/bin/python" flow/routed_checks.py --venv "$(FV_VENV)" $(1); \
	routed=$$?; [ $$routed -gt $$status ] && status=$$routed; exit $$status

flow-cpu-par: $(FV_VENV)/bin/klt
	$(call RUN_CPU_PAR,)

flow-cpu-par-write: $(FV_VENV)/bin/klt
	$(call RUN_CPU_PAR,--write)

# Equivalence proof (issue #109): rebuild the hold-repaired adderless_core
# the layout uses, prove every output and next-state bit equal to the
# unmutated RTL with the PDK's functional cell semantics, require both
# controls (mutant core, one substituted gate) to mismatch, and reproduce
# flow/evidence/cpu-equiv.json.  Needs the pinned venv, yosys and openroad
# on PATH and the installed gf180mcu PDK (flow/README.md, "Equivalence").
flow-equiv: $(FV_VENV)/bin/klt
	python3 flow/flow_equiv.py --venv $(FV_VENV)

flow-equiv-write: $(FV_VENV)/bin/klt
	python3 flow/flow_equiv.py --venv $(FV_VENV) --write

# Stale-evidence gate and the prover's verdict tests: standard library
# only, no tool or PDK.
equiv-current:
	python3 -B flow/flow_equiv.py --current

equiv-tests:
	python3 -I -B tools/test_equiv.py

# Item 7. Reuse a saved route with ROUTED_FLAGS=--from-par.
cpu-routed cpu-routed-write: $(FV_VENV)/bin/klt
	"$(FV_VENV)/bin/python" flow/routed_sim.py --venv "$(FV_VENV)" $(ROUTED_FLAGS) $(if $(filter cpu-routed-write,$@),--write)

# DF.13_MV / DF.14_MV on the routed DEF flow-cpu-par leaves behind, which
# the DRC deck only approximates.  Check mode against
# flow/evidence/cpu-tap-distance.json; includes a no-tap control.
flow-cpu-tap: $(FV_VENV)/bin/klt
	"$(FV_VENV)/bin/python" flow/tap_distance.py

# Its regression tests: the pinned venv only, no PDK or engine.
tap-distance-tests: $(FV_VENV)/bin/klt
	"$(FV_VENV)/bin/python" -I -B tools/test_tap_distance.py

# With-adder comparison (issue #87, DR-0006 row 11): the product core and
# the adder-ref baseline (variants/adder_ref/) through one flow -- both
# syntheses, both hold repairs, the structural no-adder check (the product
# must pass, the baseline must be rejected), both variants' RTL and mapped
# suites, the five-view timing and power estimates and the addition
# workloads -- writing or checking measurements/adder-ref-comparison.json
# and the table generated from it.  Same hosts and pins as flow-cpu; every
# number is a pre-layout estimate (flow/README.md, "With-adder comparison").
compare: $(FV_VENV)/bin/klt
	python3 flow/flow_compare.py --venv $(FV_VENV)

compare-write: $(FV_VENV)/bin/klt
	python3 flow/flow_compare.py --venv $(FV_VENV) --write

# Hermetic tests of the adder-ref variant (issue #87): the committed core
# is the derivation of the product core, then the assembler, simulator,
# agreement manifest and traces, workloads and flow verdicts.  Standard
# library only; no simulator, PDK or cocotb.
adder-ref-tests:
	python3 -I -B variants/adder_ref/generate.py
	python3 -I -B variants/adder_ref/test_adder_ref.py

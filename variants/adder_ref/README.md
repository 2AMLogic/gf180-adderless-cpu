# adder-ref: the with-adder baseline (DR-0006, issue #87)

The baseline of the [with-adder comparison](../../measurements/README.md):
this CPU with **exactly one ISA feature added**, `ADD A,r` -- A <- A + r
mod 256, C <- carry-out, Z <- result == 0, one cycle -- on the seven
SHL-slot aliases `01 110 rrr`, rrr != 000 (raw `0x71`-`0x77`), as DR-0006
"Baseline" fixes it.  Canonical `SHL` (`0x70`) stays SHL, the SHR aliases
(`0x79`-`0x7F`) stay SHR, the 50 reserved encodings still halt, `ADD A,A`
does not exist and `SUB` is still illegal.  Registers, I/O, interrupts,
cycle counts and the INC/DEC/CMP logic are the product's: DR-0006 lets
synthesis collapse the latter onto the adder where it chooses, and lifts
only the product's `addf`/`addh` exclusion for this build.

**Isolation.** Nothing here is named by a product entry point.  The RTL is
generated from the product core, the assembler and simulator are the
product modules loaded by path with the ADD encoding and semantics added,
and the no-adder check rejects the netlist mapped from here by design.

## Files

| File | What it is |
| --- | --- |
| `generate.py` | Derives `adder_ref_core.v` from `rtl/adderless_core.v`: the header and the SHL decode arm are replaced, nothing else. Fails when the committed file is stale. |
| `adder_ref_core.v` | The generated core. Module name `adderless_core`, so the wrapper, benches, state map and timing scripts read it unchanged; the isolation is the path. |
| `adder_ref_asm.py` | `asm/adderless_asm.py` with `ADD A,r` -> `0x70 \| rrr`; `ADD A,A` is an error. |
| `adder_ref_sim.py` | `sim/adderless_sim.py`'s `Cpu` with ADD. Written from DR-0006, not from the RTL: the cycle reference the RTL is checked against. |
| `ref_bench.py` | The product benches with one scoreboard rule added: ADD reads its register, so ADD of a never-written register is refused on both sides. |
| `test_adder_ref_cpu.py` | cocotb: the product's 33 other directed tests unchanged on this core, `every_defined_opcode` and `boundary_values` with ADD where DR-0006 puts it, and ADD's own cases (all seven encodings against edge values, 0xFF + 0x01 and 0x01 + 0x02, carry chains, flags across an interrupt, the unwritten-register refusal). 41 tests. |
| `agreement_ref.py`, `agreement.json`, `programs/` | The agreement suite on this core: the product's 23 canonical programs (its traces must reproduce the product's committed ones byte for byte) plus seven ADD programs with their rows from DR-0006. |
| `traces/` | The ADD programs' committed simulator and RTL traces. |
| `workloads.py` | The addition workloads of the comparison, each written for both cores. |
| `test_adder_ref.py` | Hermetic tests of all of the above (`make adder-ref-tests`). |

## Run it

```sh
make adder-ref-tests     # hermetic: stdlib only
make compare             # both cores through flow/flow_compare.py; the
                         # committed measurements/ record must reproduce
make compare-write       # regenerate the record and its table
```

The flow synthesizes both cores from committed requests
(`flow/request-synth-cpu.json` and `flow/request-synth-adder-ref.json`),
repairs hold, runs the structural check (product passes, baseline
rejected), runs each core's RTL and mapped suites, times both at the five
DR-0006 views and measures the workloads.  The numbers and what they mean
are in [`measurements/README.md`](../../measurements/README.md).

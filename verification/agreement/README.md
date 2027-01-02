# agreement: the simulator and the RTL agree cycle for cycle

The DR-0005 agreement rule, enforced. Every program in
[`suite.json`](suite.json) is assembled once ([`asm/`](../../asm/README.md)),
run in the simulator ([`sim/`](../../sim/README.md)) and on the RTL
([`tb_cpu.v`](../tb_cpu.v), driven by [`rtl_bench.py`](rtl_bench.py)), and
the two traces are compared on every field of every cycle.

The same module also runs on the mapped core: `make flow-cpu` points it
at the hold-repaired netlist with `ADDERLESS_STATE_MAP` set, and the
mapped core's traces must agree with the simulator's and reproduce these
committed ones ([`../README.md`](../README.md), "Mapped agreement";
issue #85). `rtl_bench.py` reads the core through `cpu_bench.Bench` for
that reason, never a hierarchy path of its own.

```sh
make agreement          # exit 0 = PASS: the traces agree and the committed
                        # traces and report reproduce
make agreement-control  # the mutant core must fail on a comparator report
make agreement-tests    # hermetic (standard library only)
python3 tools/agreement.py --venv .venv-fv            # the command behind the target
```

Needs what `make cpu` needs: `uv`, `iverilog`/`vvp` 13.0 and network once
for `.venv-fv`. From a clean checkout `make agreement` creates the venv,
assembles every program, runs both sides, compares and checks the
committed evidence.

## What runs

One cocotb test per program ([`../test_agreement.py`](../test_agreement.py)),
each booting from reset with IE=0 and IRQ low unless its schedule says
otherwise:

| Programs | Cover |
|---|---|
| `taken_jz`, `wrapping_call_ret`, `rei`, `out_in`, `reserved_f8`, `halt_vs_irq`, `legal_nop_counterpart`, `helper_ret`, `helper_early_rei` | the DR-0005 method 1 images, with the record's rows checked against **both** traces |
| `first_write`, `wrap_fetch`, `cmp_branch_irq`, `wai`, `wai_masked` | the first write after reset, two-byte fetches across the 0x7FF/0x000 wrap, an interrupt between `CMP` and its branch, enabled and masked `WAI` |
| `opcodes`, `control_flow`, `stack`, `ports`, `reserved_operand` | the DR-0001 conformance set, each conditional branch taken and not taken, `JMP`/`CALL` with stack entries present, `RET` with several entries and with none, stack overflow and DR-0007's empty pop, every port transfer case, reserved values as data |
| `reserved_halt`, `reserved_wrap`, `shift_alias` | families: all 50 reserved bytes at 0x000 and at 0x7FF, and the 14 `SHL`/`SHR` alias bytes the assembler never emits |
| `unwritten_read`, `unwritten_read_alu` | a read before the first write: both sides must refuse, at the same cycle |

`make agreement-tests` fails if the programs together stop fetching any of
the 256 opcode bytes as an opcode.

Reserved bytes and the never-emitted aliases are patched into the image
(`patch`, `each` in the manifest) because the assembler refuses or never
emits them; every other byte comes from the `.asm` source.

## Same files on both sides

Both sides take the image, the reset, the IRQ schedule and the bus drivers
from the manifest. The schedule is turned into one `sim/bench.Bench`, and
that same object is the outside world of the RTL too: each cycle
`rtl_bench.TraceBench` hands it the CPU's pins (ACK, strobe, select) and
applies the IRQ level and drivers it returns. The interrupt controller
holds `irq` until the ACK pin rises, withdraws it and drives the vector,
on both sides by the same code.

## What is compared

`compare.py` walks both traces from cycle 1 and reports the first cycle
and field that differ. Every key of the [trace format](../../sim/README.md#trace-format)
is compared: A, R0–R6, PC, Z, C, IE, the saved Z/C, the eight return
entries, `prog_addr`, byte consumption, `halt`, ACK, strobe, select, bus
owner and bus value. Exactly two things are masked, both written `null`:
a register never written since reset and an invalid stack entry. A `null`
where the other side has a value, or an unknown bit in a defined value,
fails. So does a missing, extra or shifted row (reported as such when the
rest of the trace still lines up), a trace that starts late, ends early
or goes on late, and an empty trace, which is BLOCKED rather than a
verdict.

## Negative controls

- **In the cocotb run** (`comparator_rejects_altered_traces`): real,
  agreeing traces are altered one way at a time and the comparator must
  reject each for that reason: a one-cycle shift with the same final
  state, an extra row, a flipped bit in each flag, address and pin field,
  an early end, a late end, a late start, an empty trace, an unknown bit,
  and a register or stack entry reported invalid.
- **Hermetically** (`make agreement-tests`): the same alterations applied
  to the committed traces, and the committed traces checked against the
  records' rows and against a fresh simulator run (standard library only).
- **The mutant** (`make agreement-control`): the `ADDERLESS_MUTATE` core
  (taken conditional branch one cycle short) must fail every program that
  takes a conditional branch, and each failure must carry a comparator
  report naming the cycle. A mutant that passes one, or fails for another
  reason, is CONTROL_DEFECT; a run that compared no row is CONTROL_BLOCKED.

The cocotb module's trace checks are in [`rtl_checks.py`](rtl_checks.py):
taking a trace from a bench, recognizing a refusal, holding both traces to
the record's rows, and requiring a rejection to name its kind, cycle and
field. The adder-ref baseline's module
([`test_adder_ref_agreement.py`](../../variants/adder_ref/test_adder_ref_agreement.py))
imports the same functions, so both cores are judged by one copy.

## What is committed

- `suite.json` and `programs/*.asm`: the sources, the run lengths, the
  input schedules, the patches, and the rows the decision records give.
- `traces/<program>.sim.json` and `.rtl.json`: the paired traces, one
  compact row per line. `tools/agreement.py` regenerates the simulator's
  files from the manifest and takes the RTL's from the cocotb run; in
  check mode each must reproduce its committed file and the two must
  agree. `--write` installs them only after that holds.
- [`../evidence/agreement.json`](../evidence) and `agreement-control.json`:
  the klt reports with provenance, in the shape and with the statuses of
  [`tools/smoke.py`](../../tools/smoke.py) (PASS 0, FAIL 1, NOT_RUN and
  BLOCKED 2, STALE 3).

## Random programs (issue #104)

```sh
make random             # all 200 seeds; the record and table reproduce
make random-control     # the mutant core must fail on comparator reports
make random-ci          # seeds 0-19 and their control (the CI lane)
make random-seed SEED=7 # one seed by itself
```

[`randprog.py`](randprog.py) makes a program and its input schedule (IRQ
requests with vectors, port data) from a seed; its docstring says why every
program is legal and ends.  **The end** is a halt on the reserved byte at the
program's `end` label, followed by four halted cycles.  A program not there
within 10,000 cycles, or halted elsewhere, fails.
[`../test_random_programs.py`](../test_random_programs.py) compares one seed
per test with `compare.py`, so a failure names the seed, cycle and field.
[`tools/random_agreement.py`](../../tools/random_agreement.py) records
[`../evidence/random.json`](../evidence/random.json) (seeds, a hash of each
program and schedule, rows compared, RTL hashes, tool versions),
`random-control.json`, and the [coverage table](random_coverage.md), which
[`coverage.py`](coverage.py) computes from the executed traces.  The check
fails if a mnemonic, a conditional branch outcome, an `IN` or `OUT` port or
an accepted interrupt is missing.  Traces are not committed: a seed
regenerates them.

Every selected seed needs its own comparison evidence (its test, and every
row when it passes), whether or not the record holds it; a filtered or
partial run writes nothing.

Not generated: reserved bytes other than the final one, `SHL`/`SHR` alias
bytes, unwritten reads, stack overflow and empty pops, raw IRQ pulses, and
masked `WAI` (it never ends).  These are left to the directed suite and to
`test_cpu.py`.  `WAI`→`RET` and `WAI`→`WAI`
cannot occur with these programs: the instruction fetched after `WAI` is a
handler's first, and handlers hold neither as their first instruction.

A mismatch is reduced to a small program and filed as its own issue;
`spec/decisions/` decides which side is wrong.

## Not here

Timing inside a cycle (the traces describe the transfer window only);
synthesized or routed netlists; comparison at instruction boundaries;
the environment faults the simulator stops on with an exception (bus
contention, a missing driver), which are `test_cpu.py`'s bus-monitor
tests; and DR-0004's sweeps over all 256 vectors and every request phase.

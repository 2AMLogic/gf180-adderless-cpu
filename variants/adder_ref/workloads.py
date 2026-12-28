"""Addition workloads for the with-adder comparison (DR-0006, issue #87).

A few small programs that need addition, each written for both cores
from one specification: the same inputs, the same result and the same
last instruction (the program's final OUT), so program bytes and
execution cycles count the same work on both.  On the adder-ref core the
addition is `ADD A,r`. For the fixed sums, both cores also run the same
INC program. On the adderless core addition is written two ways,
both named by DR-0001's "What the set deliberately omits":

* `adderless-inc` -- `INC` in a loop, once per unit of the addend.  Cheap
  for small constants, proportional to the addend's value otherwise.
* `adderless-carry` -- the carry-propagation loop: a' = a ^ b,
  b' = (a & b) << 1, until b' = 0.  Proportional to the number of carry
  rounds, independent of the addend's magnitude; needs two scratch
  registers.

Every program leaves the result in A and writes it to its ports. At the
final OUT, Z indicates a zero result except in `sum1to10`, where it
indicates that `DEC R6` exhausted the loop counter. The carry-out flag C
is recorded for each implementation. `poll` is the control: the same
source on both cores, with no addition.

measure() assembles each variant with its own assembler and runs it on
its own simulator, from reset to the closing edge that retires the final
OUT, and returns the bytes, the cycles, the inputs and the outputs.
Standard library only.
"""

from __future__ import annotations

import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
for path in (HERE, REPO / "asm", REPO / "sim"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import adder_ref_asm  # noqa: E402
import adder_ref_sim  # noqa: E402
import adderless_asm  # noqa: E402
import adderless_sim  # noqa: E402
import bench  # noqa: E402

VARIANTS = {
    "adder-ref": (adder_ref_asm, adder_ref_sim.Cpu),
    "adder-ref-inc": (adder_ref_asm, adder_ref_sim.Cpu),
    "adderless": (adderless_asm, adderless_sim.Cpu),          # the control workload
    "adderless-inc": (adderless_asm, adderless_sim.Cpu),
    "adderless-carry": (adderless_asm, adderless_sim.Cpu),
}

# The carry-propagation loop as a subroutine at 0x100: A <- (A + R1) mod
# 256, Z <- (A == 0); clobbers R1, R2, R3; C is lost.  k rounds = 10k
# cycles including RET and the OR that sets Z.
CARRY_SUB = """
        .org 0x100
add:                    ; A <- (A + R1) mod 256; Z <- (A == 0); C lost
again:  MOV  R2,A
        XOR  A,R1       ; A = a ^ b
        MOV  R3,A
        MOV  A,R2
        AND  A,R1       ; A = a & b
        SHL             ; A = (a & b) << 1; Z <- (A == 0): no carry left
        MOV  R1,A
        MOV  A,R3       ; A = a ^ b, the partial sum
        JNZ  again
        OR   A,A        ; Z <- (result == 0)
        RET
"""

# INC in a loop, as a subroutine at 0x100: A <- (A + R1) mod 256,
# Z <- (A == 0); clobbers R1, R2; C is lost.  n = R1: 5n + 8 cycles.
INC_SUB = """
        .org 0x100
add:                    ; A <- (A + R1) mod 256; Z <- (A == 0); C lost
        MOV  R2,A
        MOV  A,R1
        OR   A,R1       ; Z <- (R1 == 0)
        JZ   done
again:  INC  R2
        DEC  R1
        JNZ  again
done:   MOV  A,R2
        OR   A,A        ; Z <- (result == 0)
        RET
"""

POLL = """
        IN   #2
        OUT  #5
        IN   #3
        OUT  #6
        IN   #2
        OUT  #5
"""

FIXED_INC = """
        LDA  A,#0xFF
        INC  A
        OUT  #0
        LDA  A,#0x01
        INC  A
        INC  A
        OUT  #1
        LDA  A,#0x00
        OUT  #2
        LDA  A,#0x7F
        INC  A
        OUT  #3
"""

WORKLOADS = [
    {
        "name": "byte_sum4",
        "what": "sum of four bytes read from ports 1-4, mod 256, to port 0",
        "outs": 1,
        "inputs": [
            {"case": "no wrap", "ports": {1: [0x3C], 2: [0x55], 3: [0x11], 4: [0x2A]}},
            {"case": "wraps", "ports": {1: [0xF0], 2: [0x30], 3: [0x40], 4: [0x80]}},
        ],
        "source": {
            "adder-ref": """
        IN   #1
        MOV  R1,A
        IN   #2
        ADD  A,R1
        MOV  R1,A
        IN   #3
        ADD  A,R1
        MOV  R1,A
        IN   #4
        ADD  A,R1
        OUT  #0
""",
            "adderless-carry": """
        IN   #1
        MOV  R1,A
        IN   #2
        CALL add
        MOV  R1,A
        IN   #3
        CALL add
        MOV  R1,A
        IN   #4
        CALL add
        OUT  #0
""" + CARRY_SUB,
            "adderless-inc": """
        IN   #1
        MOV  R1,A
        IN   #2
        CALL add
        MOV  R1,A
        IN   #3
        CALL add
        MOV  R1,A
        IN   #4
        CALL add
        OUT  #0
""" + INC_SUB,
        },
    },
    {
        "name": "incr5",
        "what": "a byte from port 1 plus the constant 5, to port 0",
        "outs": 1,
        "inputs": [
            {"case": "zero", "ports": {1: [0x00]}},
            {"case": "nonzero", "ports": {1: [0x10]}},
            {"case": "wraps", "ports": {1: [0xFB]}},
        ],
        "source": {
            "adder-ref": """
        IN   #1
        MOV  R0,#5
        ADD  A,R0
        OUT  #0
""",
            "adderless-carry": """
        IN   #1
        MOV  R0,#5
loop:   MOV  R2,A
        XOR  A,R0
        MOV  R3,A
        MOV  A,R2
        AND  A,R0
        SHL
        MOV  R0,A
        MOV  A,R3
        JNZ  loop
        OR   A,A
        OUT  #0
""",
            "adderless-inc": """
        IN   #1
        MOV  R0,#5
loop:   INC  A
        DEC  R0
        JNZ  loop
        OR   A,A
        OUT  #0
""",
        },
    },
    {
        "name": "dr0006_cases",
        "what": "four fixed sums to ports 0-3: 0xFF+0x01, 0x01+0x02, "
                "0x00+0x00 and 0x7F+0x01",
        "outs": 4,
        "inputs": [{"case": "fixed", "ports": {}}],
        "source": {
            "adder-ref": """
        LDA  A,#0xFF
        MOV  R0,#0x01
        ADD  A,R0
        OUT  #0
        LDA  A,#0x01
        MOV  R0,#0x02
        ADD  A,R0
        OUT  #1
        LDA  A,#0x00
        MOV  R0,#0x00
        ADD  A,R0
        OUT  #2
        LDA  A,#0x7F
        MOV  R0,#0x01
        ADD  A,R0
        OUT  #3
""",
            "adderless-carry": """
        LDA  A,#0xFF
        MOV  R1,#0x01
        CALL add
        OUT  #0
        LDA  A,#0x01
        MOV  R1,#0x02
        CALL add
        OUT  #1
        LDA  A,#0x00
        MOV  R1,#0x00
        CALL add
        OUT  #2
        LDA  A,#0x7F
        MOV  R1,#0x01
        CALL add
        OUT  #3
""" + CARRY_SUB,
            "adderless-inc": FIXED_INC,
            "adder-ref-inc": FIXED_INC,
        },
    },
    {
        "name": "sum1to10",
        "what": "1 + 2 + ... + 10 in a loop, to port 0",
        "outs": 1,
        "final_z": 1,  # DEC R6 sets Z when the loop counter reaches zero.
        "inputs": [{"case": "fixed", "ports": {}}],
        "source": {
            "adder-ref": """
        LDA  A,#0
        MOV  R0,#0
        MOV  R6,#10
loop:   INC  R0
        ADD  A,R0
        DEC  R6
        JNZ  loop
        OUT  #0
""",
            "adderless-carry": """
        LDA  A,#0
        MOV  R0,#0
        MOV  R6,#10
loop:   INC  R0
        MOV  R1,R0
        CALL add
        DEC  R6
        JNZ  loop
        OUT  #0
""" + CARRY_SUB,
            "adderless-inc": """
        LDA  A,#0
        MOV  R0,#0
        MOV  R6,#10
loop:   INC  R0
        MOV  R1,R0
        CALL add
        DEC  R6
        JNZ  loop
        OUT  #0
""" + INC_SUB,
        },
    },
    {
        "name": "poll",
        "what": "control: three bytes moved between ports, no addition",
        "outs": 3,
        "inputs": [{"case": "fixed", "ports": {2: [0x5A, 0xA5], 3: [0x33]}}],
        "source": {"adder-ref": POLL, "adderless": POLL},
    },
]



def source_of(workload, variant):
    return workload["source"][variant]


def image_bytes(program) -> int:
    """Encoded bytes of a program's instructions (no padding, no .org gap)."""
    return sum(len(s.data) for s in program.statements if s.mnemonic is not None)


def measure(workload, variant, inputs):
    """-> one run's record: bytes, cycles to the final OUT, inputs, outputs
    and the final A, Z and C, from the variant's own assembler and
    simulator."""
    asm, cpu_class = VARIANTS[variant]
    name = f"{workload['name']}/{variant}"
    program = asm.assemble(source_of(workload, variant), name)
    ports = {p: list(v) for p, v in inputs["ports"].items()}
    cpu = cpu_class(program.image, bench.Bench(ports=ports))
    writes, cycles = [], None
    cycle_limit = 4096
    for _ in range(cycle_limit):
        row = cpu.step()
        if row["strobe"]:
            writes.append((row["strobe"].bit_length() - 1, row["bus"]))
        if len(writes) == workload["outs"]:
            cycles = row["cycle"]          # this edge retires the final OUT
            break
    if cycles is None:
        raise ValueError(f"{name}: reached {len(writes)} of "
                         f"{workload['outs']} OUTs within {cycle_limit} cycles")
    return {"bytes": image_bytes(program), "cycles": cycles,
            "inputs": {str(p): v for p, v in inputs["ports"].items()},
            "outputs": [list(w) for w in writes],
            "a": cpu.a, "z": cpu.z, "c": cpu.c,
            "r": list(cpu.r)}


def results():
    """Every workload, input set and variant.  The adder-ref record is
    the reference each adderless record is compared with; a workload's
    variants must match its outputs and A, and satisfy the workload's
    final Z contract."""
    out = []
    for workload in WORKLOADS:
        for inputs in workload["inputs"]:
            runs = {v: measure(workload, v, inputs) for v in workload["source"]}
            if "adder-ref-inc" in runs:
                for key in ("bytes", "cycles", "c"):
                    if runs["adder-ref-inc"][key] != runs["adderless-inc"][key]:
                        raise ValueError(f"shared INC program differs on {key}")
            ref = runs["adder-ref"]
            expected = {"outputs": ref["outputs"], "a": ref["a"],
                        "z": workload.get("final_z", int(ref["a"] == 0))}
            for v, rec in runs.items():
                actual = {key: rec[key] for key in expected}
                if actual != expected:
                    raise ValueError(f"{workload['name']}/{inputs['case']}: "
                                     f"{v} result {actual}, expected {expected}")
            out.append({"workload": workload["name"], "what": workload["what"],
                        "case": inputs["case"], "runs": runs})
    return out


def delta(ref, adderless, key):
    """adderless minus adder-ref, absolute and in percent of the
    reference (None when the reference is zero)."""
    d = adderless[key] - ref[key]
    return {"ref": ref[key], "adderless": adderless[key], "delta": d,
            "percent": None if ref[key] == 0 else round(100.0 * d / ref[key], 1)}

"""Directed tests of the adder-ref core (DR-0006, issue #87).

Run on the adder-ref RTL and on its mapped netlist, in rtl/adderless_cpu.v's
wrapper through verification/tb_cpu.v, like verification/test_cpu.py.
Three groups:

1. The product's directed tests, unchanged, on this core: every test of
   verification/test_cpu.py that does not fetch 0x71-0x77 (the bytes
   DR-0006 gives ADD) is re-registered here as is.
2. The two product tests that do, `every_defined_opcode` and
   `boundary_values`, with their expectations changed only where DR-0006
   changes them: the seven ADD bytes add instead of shifting.  The
   product's SHL tests of those bytes stay on the product.
3. ADD's own cases: all seven encodings against edge values, the
   DR-0006 admission cases 0xFF + 0x01 -> 0x00 (C=1, Z=1) and
   0x01 + 0x02 -> 0x03 (C=0, Z=0), the carry chain, the flag consumers,
   and that ADD of a never-written register is refused.

The expected values are written here from DR-0006; the reference
arithmetic in this file is testbench code.
"""

import os
import random
import sys

import cocotb
from cocotb.triggers import Timer

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "verification"))

import test_cpu  # noqa: E402
from cpu_bench import FETCH, NOP, WAIT  # noqa: E402
from ref_bench import RefBench  # noqa: E402

# The product tests that fetch 0x71-0x77 as SHL aliases; every other
# product test is shared and re-registered below unchanged.
PRODUCT_ONLY = ("every_defined_opcode", "boundary_values")
_GENERATOR = type(test_cpu.reset_state)
SHARED = sorted(name for name, gen in vars(test_cpu).items()
                if isinstance(gen, _GENERATOR) and name not in PRODUCT_ONLY)


def _shared(gen):
    async def test(dut):
        await gen.func(dut)
    test.__name__ = test.__qualname__ = gen.name
    test.__doc__ = "(shared with the product) " + (gen.doc or "")
    return cocotb.test()(test)


for _name in SHARED:
    globals()[_name] = _shared(getattr(test_cpu, _name))


def is_add(op):
    """The seven SHL-slot aliases DR-0006 gives to ADD A,r."""
    return op & 0xF8 == 0x70 and op & 7 != 0


def defined_model(op, operand, st):
    """test_cpu.defined_model, with ADD A,r where DR-0006 puts it."""
    if not is_add(op):
        return test_cpu.defined_model(op, operand, st)
    r = list(st["regs"])
    total = r[0] + r[op & 7]
    r[0] = total & 0xFF
    return 1, dict(regs=r, z=int(r[0] == 0), c=int(total > 0xFF),
                   ie=st["ie"], stack=list(st["stack"]), writes=[], pc=1)


async def check_opcode(b, op, operand, st):
    await b.reset({0: [op, operand]})
    b.poke(a=st["regs"][0], regs=dict(enumerate(st["regs"][1:], 1)),
           z=st["z"], c=st["c"], ie=st["ie"], stack=st["stack"])
    b.core.saved_z.value = st["saved_z"]
    b.core.saved_c.value = st["saved_c"]
    b.in_data[op & 7] = [st["in_value"]]
    await b.settle()
    cycles, want = defined_model(op, operand, st)
    snaps = await b.run_instruction()
    where = f"opcode {op:#04x} operand {operand:#04x} state {st}"
    assert len(snaps) == cycles, f"{where}: {len(snaps)} cycles, not {cycles}"
    assert b.state() == (WAIT if op == 0xE2 else FETCH), where
    got = dict(regs=[b.reg(i) for i in range(8)], z=b.flags()[0],
               c=b.flags()[1], ie=b.flags()[2],
               stack=list(b.valid_stack().values()), writes=b.writes,
               pc=int(b.dut.prog_addr.value))
    assert got == want, f"{where}:\n got {got}\nwant {want}"


# -- 2. the two product tests, with ADD where DR-0006 puts it -----------------

@cocotb.test()
async def every_defined_opcode(dut):
    """All 206 defined opcodes on the adder-ref core: result, flags, PC,
    stack and cycle count, each with both flag polarities."""
    defined = [op for op in range(256) if op not in test_cpu.RESERVED]
    assert len(defined) == 206
    rng = random.Random(66)
    b = RefBench(dut)
    for op in defined:
        for polarity in (0, 1):
            st = test_cpu.random_state(rng, z=polarity, c=polarity)
            await check_opcode(b, op, rng.randrange(256), st)


@cocotb.test()
async def boundary_values(dut):
    """Wraps, shift capture, compare outcomes, zero results and the ADD
    boundaries, on the adder-ref core."""
    rng = random.Random(1)
    b = RefBench(dut)
    edges = (0x00, 0x01, 0x0F, 0x7F, 0x80, 0xFE, 0xFF)
    for value in edges:
        for field in range(8):
            for op in (0x40 | field, 0x48 | field):     # INC, DEC
                st = test_cpu.random_state(rng)
                st["regs"][field] = value
                await check_opcode(b, op, 0, st)
        for op in (0x70, 0x77, 0x78, 0x7F):             # SHL, ADD A,R6, SHR x2
            st = test_cpu.random_state(rng)
            st["regs"][0] = value
            await check_opcode(b, op, 0, st)
        for other in edges:                             # AND OR XOR CMP
            for op in (0x51, 0x59, 0x61, 0x69):
                st = test_cpu.random_state(rng)
                st["regs"][0], st["regs"][1] = value, other
                await check_opcode(b, op, 0, st)
        await check_opcode(b, 0xC0, value, test_cpu.random_state(rng))
        await check_opcode(b, 0xD8, 0, test_cpu.random_state(rng, in_value=value))


# -- 3. ADD's own cases ---------------------------------------------------------

@cocotb.test()
async def add_all_seven_encodings_exhaustive(dut):
    """Each of 0x71-0x77 adds its own register: every pair of edge values
    through every encoding, one cycle each: A mod 256, C = carry-out,
    Z = result == 0, the addend unchanged."""
    b = RefBench(dut)
    edges = (0x00, 0x01, 0x02, 0x03, 0x7E, 0x7F, 0x80, 0x81, 0xFD, 0xFE, 0xFF)
    for field in range(1, 8):
        op = 0x70 | field
        await b.reset({0: [op] * 128})
        b.written.add(field)
        for a in edges:
            for r in edges:
                b.core.a.value = a
                getattr(b.core, f"r{field - 1}").value = r
                await b.cycle()
                await b.settle()
                total = a + r
                where = f"{op:#04x}: {a:#04x} + {r:#04x}"
                assert (b.reg(0), b.flags()[:2]) == (
                    total & 0xFF, (int(total & 0xFF == 0), int(total > 0xFF))), where
                assert b.reg(field) == r, where + ": the addend changed"


@cocotb.test()
async def dr0006_add_admission_cases(dut):
    """0xFF + 0x01 -> 0x00 (C=1, Z=1) and 0x01 + 0x02 -> 0x03 (C=0, Z=0),
    on each of the seven encodings, with the flags consumed by a branch."""
    for field in range(1, 8):
        op, mov = 0x70 | field, 0xC0 | field << 1
        b = RefBench(dut)
        # LDA A,#0xFF; MOV r,#0x01; ADD A,r; JC 0x010; NOP; 0x010: NOP
        await b.reset({0: [0xC0, 0xFF, mov, 0x01, op, 0x98, 0x10, NOP],
                       0x010: [NOP]})
        s = await b.run(9)
        assert (s[5].a, s[5].z, s[5].c) == (0x00, 1, 1), f"{op:#04x}"
        assert [(x.pc, x.byte) for x in s[6:]] == [
            (0x006, 0x10), (0x007, None), (0x010, NOP)], f"{op:#04x}"
        # LDA A,#0x01; MOV r,#0x02; ADD A,r; JNZ 0x010; NOP; 0x010: NOP
        await b.reset({0: [0xC0, 0x01, mov, 0x02, op, 0x90, 0x10, NOP],
                       0x010: [NOP]})
        s = await b.run(9)
        assert (s[5].a, s[5].z, s[5].c) == (0x03, 0, 0), f"{op:#04x}"
        assert [(x.pc, x.byte) for x in s[6:]] == [
            (0x006, 0x10), (0x007, None), (0x010, NOP)], f"{op:#04x}"
        await b.settle()
        assert b.reg(field) == 0x02


@cocotb.test()
async def add_carries_propagate(dut):
    """Carries through every bit position, one cycle each."""
    b = RefBench(dut)
    for a, r, want, c in ((0xFF, 0x01, 0x00, 1), (0x7F, 0x01, 0x80, 0),
                          (0x80, 0x80, 0x00, 1), (0x01, 0xFF, 0x00, 1),
                          (0xAA, 0x55, 0xFF, 0), (0x55, 0x55, 0xAA, 0),
                          (0x00, 0x00, 0x00, 0), (0xFE, 0x02, 0x00, 1),
                          (0x01, 0x7F, 0x80, 0), (0xC3, 0x3C, 0xFF, 0)):
        await b.reset({0: [0xC0, a, 0xC2, r, 0x71, NOP]})
        s = await b.run(7)
        assert (s[5].a, s[5].z, s[5].c) == (want, int(want == 0), c), \
            f"{a:#04x} + {r:#04x}"
        assert [(x.pc, x.byte) for x in s[4:6]] == [(0x004, 0x71), (0x005, NOP)]


@cocotb.test()
async def add_flags_survive_interrupt(dut):
    """ADD's C and Z are saved on entry and restored by REI (DR-0004)."""
    # CALL init / REI; LDA A,#0xFF; MOV R0,#0x01; ADD A,R0 (C=1, Z=1); JZ 0x330
    b = RefBench(dut)
    await b.reset({0x000: [0xF0, 0x20, 0xC0, 0xFF, 0xC2, 0x01, 0x71, 0x8B, 0x30],
                   0x020: [0xE1],
                   0x700: [0xE4, 0xE1],         # handler: CLC; REI
                   0x330: [NOP]})
    b.vectors = [0x00]
    await b.run(8)                     # CALL, REI, LDA
    b.irq = True                       # E0 at MOV cycle 1; accept after the ADD
    trace = await b.run(30)
    (i, pushed), = test_cpu.acks(trace)
    assert pushed == 0x007
    add = test_cpu.fetch_of(trace, 0x006)[0]
    assert (trace[add].a, trace[add + 1].c, trace[add + 1].z) == (0xFF, 1, 1)
    assert test_cpu.fetch_of(trace, 0x330), "restored Z did not take JZ"


@cocotb.test()
async def add_is_not_shl_and_shl_stays(dut):
    """0x70 shifts; 0x71-0x77 add; 0x79-0x7F still shift right."""
    b = RefBench(dut)
    await b.reset({0: [0xC0, 0x81, 0xC2, 0x40, 0x70, 0x71, 0x78, 0x7F, 0x79]})
    await b.run(4)
    s = await b.run(5)
    got = [(x.pc, x.byte, x.a, x.z, x.c) for x in s]
    want = [(0x004, 0x70, 0x81, 0, 0), (0x005, 0x71, 0x02, 0, 1),
            (0x006, 0x78, 0x42, 0, 0), (0x007, 0x7F, 0x21, 0, 0),
            (0x008, 0x79, 0x10, 0, 1)]
    assert got == want, f"\n got {got}\nwant {want}"
    await b.run(1)
    await b.settle()
    assert (b.reg(0), b.flags()[:2]) == (0x08, (0, 0))


@cocotb.test()
async def add_of_unwritten_register_is_refused(dut):
    """ADD reads its register (DR-0002/0007): R0 is never written."""
    b = RefBench(dut)
    await b.reset({0x000: [0xC0, 0x05, 0x71]})
    try:
        await b.run(3)
    except AssertionError as error:
        assert "reads R0 before writing it" in str(error), error
    else:
        raise AssertionError("ADD A,R0 of an unwritten R0 was accepted")
    await Timer(1, unit="ns")
    await b.reset({0x000: [0xC0, 0x05, 0xC2, 0x03, 0x71, NOP]})
    await b.run(5)
    await b.settle()
    assert (b.reg(0), b.flags()[:2]) == (0x08, (0, 0))

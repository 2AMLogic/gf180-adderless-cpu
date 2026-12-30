"""Directed CPU tests from the ratified records (issue #66).

The expected values below are written from DR-0001 to DR-0005.  The
reference arithmetic in this file is testbench code; the no-adder rule
binds the CPU, not the checker.

The cycle tables are DR-0005's, checked on the RTL only: there is no
simulator or assembler yet, so this is not the DR-0005 agreement suite.
"""

import random

import cocotb
from cocotb.triggers import Timer

from cpu_bench import (ACK, FETCH, NOP, WAIT, Bench)

E = {}   # empty return stack
RESERVED = ([0x80 | ccc << 3 | a for ccc in (5, 6, 7) for a in range(8)]
            + [0xC1 | r << 1 for r in range(8)]
            + list(range(0xE6, 0xF0)) + list(range(0xF8, 0x100)))


def expect_table(snaps, rows):
    """rows: (pc, consumed byte or None, valid stack entries) per cycle."""
    got = [(s.pc, s.byte, s.stack) for s in snaps]
    assert got == rows, f"cycle table differs:\n got {got}\nwant {rows}"


async def booted(dut, image, cycles, **state):
    b = Bench(dut)
    await b.reset(image)
    if state:
        b.poke(**state)
    return b, await b.run(cycles)


# -- reset -------------------------------------------------------------------

@cocotb.test()
async def reset_state(dut):
    """DR-0002 reset table, after every resettable element has been set."""
    b = Bench(dut)
    await b.reset({0: [0xE5]})
    b.poke(a=0x5A, z=1, c=1, ie=1, stack=[0x123, 0x456], regs={1: 0x3C})
    for name in ("saved_z", "saved_c", "irq_s1", "irq_s2"):
        getattr(b.core, name).value = 1
    await b.settle()
    await b.reset({0: [0xD8]}, scrub=False)     # IN #0 at the reset vector
    await b.settle_pins()
    assert int(b.dut.prog_addr.value) == 0
    assert b.reg(0) == 0 and b.flags() == (0, 0, 0)
    assert int(b.dut.halt.value) == 0 and int(b.dut.ack.value) == 0
    assert int(b.dut.strobe.value) == 0
    for name in ("saved_z", "saved_c", "irq_s1", "irq_s2", "valid"):
        assert int(getattr(b.core, name).value) == 0, name
    assert b.reg(1) == 0x3C, "R0 must have no reset (DR-0002)"
    b.dut.rst_n.value = 0
    await b.settle_pins()
    assert int(b.dut.select.value) == 0, "select asserted during reset"
    assert b.state() == FETCH


# -- DR-0005 cycle tables ----------------------------------------------------

@cocotb.test()
async def dr0005_taken_jz_table(dut):
    b, _ = await booted(dut, {0x000: [0xC0, 0x00, 0x80, 0x10],
                              0x010: [0x8B, 0x45]}, 4)
    s = await b.run(4)
    expect_table(s, [(0x010, 0x8B, E), (0x011, 0x45, E), (0x012, None, E),
                     (0x345, NOP, E)])
    assert all((x.z, x.ie) == (1, 0) for x in s)


@cocotb.test()
async def dr0005_wrapping_call_ret_table(dut):
    b, _ = await booted(dut, {0x000: [0xE3, 0xC0, 0x00, 0x87, 0xFF],
                              0x3E3: [0xE0], 0x7FF: [0xF3]}, 5)
    s = await b.run(6)
    one = {0: 0x001}
    expect_table(s, [(0x7FF, 0xF3, E), (0x000, NOP, E), (0x001, None, E),
                     (0x3E3, 0xE0, one), (0x3E4, None, one),
                     (0x001, 0xC0, E)])
    assert all((x.z, x.ie) == (1, 0) for x in s)


@cocotb.test()
async def dr0005_rei_table(dut):
    b, _ = await booted(dut, {0x000: [0xF0, 0x10, NOP], 0x010: [0xE1]}, 3)
    s = await b.run(4)
    one = {0: 0x002}
    expect_table(s, [(0x010, 0xE1, one), (0x011, None, one),
                     (0x011, None, E), (0x002, NOP, E)])
    assert [x.ie for x in s] == [0, 0, 0, 1]


async def helper_pair(dut, helper_opcode):
    """DR-0005 handler helper returning with RET or early REI."""
    b = Bench(dut)
    await b.reset({0x000: [0xF0, 0x10, NOP, 0xE5, 0x98, 0x20],
                   0x010: [0xE1],
                   0x710: [0xF7, 0x30, 0xE4, 0xE1],
                   0x720: [0xE1],
                   0x730: [helper_opcode]})
    b.vectors = [0x10, 0x20]
    trace = await b.run(5)
    b.irq = True                      # E0: bootstrap REI retirement
    trace += await b.run(1)
    second_raised = False
    for _ in range(80):
        s = await b.cycle()
        trace.append(s)
        if s.pc == 0x730 and s.byte == helper_opcode:
            b.irq = second_raised = True   # E0 closes helper cycle 2
        if s.pc in (0x020, 0x006) and s.byte is not None:
            break
    assert second_raised and not b.vectors, "did not service two requests"
    return b, trace


def acks(trace):
    """-> [(index of the ACK cycle, pushed address)]."""
    out = []
    for i, s in enumerate(trace):
        if s.ack:
            added = set(trace[i + 1].stack) - set(s.stack)
            assert len(added) == 1
            out.append((i, trace[i + 1].stack[added.pop()]))
    return out


def fetch_of(trace, pc):
    return [i for i, s in enumerate(trace) if s.pc == pc and s.byte is not None]


def check_foreground_jc(trace, carry, cycles, next_pc):
    (jc,) = fetch_of(trace, 0x004)
    assert trace[jc].c == carry and trace[jc].stack == E
    assert [x.pc for x in trace[jc:jc + cycles]] == [0x004, 0x005,
                                                     0x006][:cycles]
    assert (trace[jc + cycles].pc, trace[jc + cycles].byte) == (next_pc, NOP)
    assert jc + cycles == len(trace) - 1


@cocotb.test()
async def dr0005_handler_helper_ret(dut):
    b, trace = await helper_pair(dut, 0xE0)
    (first, pushed1), (second, pushed2) = acks(trace)
    assert (pushed1, pushed2) == (0x004, 0x004)
    assert trace[first].c == 1 and trace[first].ie == 0
    (clc,) = fetch_of(trace, 0x712)
    assert trace[clc].ie == 0 and clc < second, "request must stay masked"
    # Outer REI restores C=1 and sets IE, then accepts at once.
    assert [x.pc for x in trace[second - 3:second + 1]] == [
        0x713, 0x714, 0x714, 0x004]
    assert (trace[second].c, trace[second].ie) == (1, 0)
    assert b.core.saved_c.value == 1
    check_foreground_jc(trace, carry=1, cycles=3, next_pc=0x020)


@cocotb.test()
async def dr0005_handler_helper_early_rei(dut):
    b, trace = await helper_pair(dut, 0xE1)
    (first, pushed1), (second, pushed2) = acks(trace)
    assert (pushed1, pushed2) == (0x004, 0x713)
    (clc,) = fetch_of(trace, 0x712)
    assert trace[clc].ie == 1 and trace[clc].c == 1
    assert second == clc + 1, "CLC must retire at E2 and accept"
    assert (trace[second].c, trace[second].pc) == (0, 0x713)
    assert b.core.saved_c.value == 0, "entry did not overwrite saved C"
    # Second REI (0x720) resumes the outer REI at 0x713.
    (handler2,) = fetch_of(trace, 0x720)
    assert trace[handler2 + 3].pc == 0x713
    check_foreground_jc(trace, carry=0, cycles=2, next_pc=0x006)


@cocotb.test()
async def dr0005_out_in_table(dut):
    b = Bench(dut)
    await b.reset({0: [0xC0, 0xA5, 0xD3, 0xDD, NOP]})
    b.in_data[5] = [0x00]
    await b.run(2)
    s = await b.run(5)
    got = [(x.pc, x.byte, x.strobe, x.select, x.owner, x.bus, x.a, x.z)
           for x in s]
    want = [(0x002, 0xD3, 0x00, 0x00, None, None, 0xA5, 0),
            (0x003, None, 0x08, 0x00, "cpu", 0xA5, 0xA5, 0),
            (0x003, 0xDD, 0x00, 0x20, None, None, 0xA5, 0),
            (0x004, None, 0x00, 0x20, "per5", 0x00, 0xA5, 0),
            (0x004, NOP, 0x00, 0x00, None, None, 0x00, 1)]
    assert got == want, f"\n got {got}\nwant {want}"
    assert b.writes == [(3, 0xA5)]
    assert all((x.ack, x.c, x.ie, x.stack) == (0, 0, 0, E) for x in s)


def check_halted(snaps, pc, held):
    for s in snaps:
        assert (s.halt, s.pc, s.byte) == (1, pc, None), s
        assert (s.strobe, s.select, s.ack, s.owner) == (0, 0, 0, None)
        assert (s.a, s.z, s.c, s.ie, s.stack) == held, s


@cocotb.test()
async def dr0005_reserved_f8_table(dut):
    b, s = await booted(dut, {0: [0xF8, NOP]}, 8)
    assert (s[0].pc, s[0].byte, s[0].halt) == (0, 0xF8, 0)
    check_halted(s[1:], 0x001, (0, 0, 0, 0, E))
    await b.reset({0: [0xC0, 0x11]})
    s = await b.run(3)
    assert [x.halt for x in s] == [0, 0, 0] and s[2].a == 0x11, \
        "reset did not clear halt"


@cocotb.test()
async def all_reserved_bytes_halt(dut):
    """All 50, with live state that must survive the fault."""
    assert len(set(RESERVED)) == 50
    b = Bench(dut)
    for op in RESERVED:
        await b.reset({0: [op]})
        b.poke(a=0x96, z=1, c=1, stack=[0x321])
        s = await b.run(6)
        assert (s[0].byte, s[0].halt) == (op, 0), f"{op:#04x}"
        check_halted(s[1:], 0x001, (0x96, 1, 1, 0, {0: 0x321}))


@cocotb.test()
async def reserved_byte_at_top_of_rom_wraps(dut):
    b = Bench(dut)
    for op in (0xF8, 0xA8, 0xC1, 0xE6):
        await b.reset({0: [0x87, 0xFF], 0x7FF: [op]})
        s = await b.run(7)
        assert (s[2].pc, s[2].byte) == (0x7FF, op)
        check_halted(s[3:], 0x000, (0, 0, 0, 0, E))


@cocotb.test()
async def reserved_values_are_data_as_operands(dut):
    b = Bench(dut)
    for value in RESERVED:
        # LDA A,#value; MOV R0,#value; then JMP/CALL with it as low byte.
        jump = 0x83 if value & 1 else 0xF3
        await b.reset({0: [0xC0, value, 0xC2, value, jump, value],
                       0x300 | value: [NOP]})
        s = await b.run(4 + (2 if jump == 0x83 else 3) + 1)
        assert not any(x.halt for x in s), f"{value:#04x} halted as data"
        assert (s[-1].pc, s[-1].byte) == (0x300 | value, NOP)
        await b.settle()
        assert (b.reg(0), b.reg(1)) == (value, value)


async def halt_vs_irq(dut, byte_at_3):
    b = Bench(dut)
    await b.reset({0: [0xF0, 0x10, NOP, byte_at_3, NOP], 0x010: [0xE1]})
    await b.run(5)
    b.irq = True                      # E0: REI retirement
    s = [await b.cycle()]
    return b, s


@cocotb.test()
async def dr0005_halt_beats_eligible_irq(dut):
    b, _ = await halt_vs_irq(dut, 0xF8)
    s = await b.run(2)                # NOP (E1), F8 (E2)
    assert (s[1].pc, s[1].byte, s[1].ie) == (0x003, 0xF8, 1)
    assert int(b.core.irq_s2.value) == 1, "IRQ was not eligible at E2"
    check_halted(await b.run(20), 0x004, (0, 0, 0, 1, E))
    assert b.irq


@cocotb.test()
async def dr0005_legal_nop_counterpart_enters_handler(dut):
    b, _ = await halt_vs_irq(dut, NOP)
    b.vectors = [0x42]
    s = await b.run(5)
    got = [(x.pc, x.byte, x.ack, x.ie, x.stack) for x in s]
    want = [(0x002, NOP, 0, 1, E),      # E1
            (0x003, NOP, 0, 1, E),      # E2: accept
            (0x004, None, 1, 0, E),     # E3: capture vector, push
            (0x004, None, 0, 0, {0: 0x004}),   # E4: redirect
            (0x742, NOP, 0, 0, {0: 0x004})]    # first handler fetch
    assert got == want, f"\n got {got}\nwant {want}"
    assert (s[2].owner, s[2].bus) == ("irqc", 0x42)


# -- remaining DR-0005 control-flow cases -------------------------------------

@cocotb.test()
async def dr0005_conditional_branch_tables(dut):
    """Each conditional branch, taken and not taken."""
    b = Bench(dut)
    held = {0: 0x111, 1: 0x222}
    for op, flag, taken_when in ((0x8B, "z", 1), (0x93, "z", 0),
                                 (0x9B, "c", 1), (0xA3, "c", 0)):
        for value in (0, 1):
            await b.reset({0: [op, 0x45]})
            b.poke(stack=[0x111, 0x222], **{flag: value})
            if value == taken_when:
                rows = [(0x000, op, held), (0x001, 0x45, held),
                        (0x002, None, held), (0x345, NOP, held)]
            else:
                rows = [(0x000, op, held), (0x001, 0x45, held),
                        (0x002, NOP, held)]
            expect_table(await b.run(len(rows)), rows)


@cocotb.test()
async def dr0005_jmp_call_ret_tables(dut):
    """JMP and CALL with entries present; RET with several and with none."""
    b = Bench(dut)
    two = {0: 0x111, 1: 0x222}
    await b.reset({0: [0x83, 0x45]})
    b.poke(stack=[0x111, 0x222])
    expect_table(await b.run(3), [(0, 0x83, two), (1, 0x45, two),
                                  (0x345, NOP, two)])
    await b.reset({0: [0xF3, 0x45]})
    b.poke(stack=[0x111, 0x222])
    expect_table(await b.run(4), [
        (0, 0xF3, two), (1, 0x45, two), (2, None, two),
        (0x345, NOP, {**two, 2: 0x002})])
    await b.reset({0: [0xE0], 0x222: [0xE0], 0x111: [0xE0]})
    b.poke(stack=[0x111, 0x222])
    one = {0: 0x111}
    expect_table(await b.run(7), [
        (0x000, 0xE0, two), (0x001, None, two),
        (0x222, 0xE0, one), (0x223, None, one),
        (0x111, 0xE0, E), (0x112, None, E),     # entry 0, then ...
        (0x000, 0xE0, E)])                      # ... its return target
    await b.reset({0x123: [0xE0], 0: [0x81, 0x23]})
    expect_table(await b.run(5), [
        (0, 0x81, E), (1, 0x23, E), (0x123, 0xE0, E), (0x124, None, E),
        (0x000, 0x81, E)])                      # empty RET goes to 0x000


# -- DR-0001 conformance ------------------------------------------------------

def defined_model(op, operand, st):
    """DR-0001 in testbench form -> (cycles, expected state).  st: dict with
    regs (8), z, c, ie, stack (list), in_value."""
    r = list(st["regs"])
    out = dict(regs=r, z=st["z"], c=st["c"], ie=st["ie"],
               stack=list(st["stack"]), writes=[])
    cls, mid, low = op >> 6, op >> 3 & 7, op & 7
    one_byte, two_byte = 1, 2

    def result(field, value):
        r[field] = value & 0xFF
        out["z"] = int(r[field] == 0)

    out["pc"] = one_byte
    cycles = 1
    if cls == 0:
        r[mid] = st["regs"][low]
    elif cls == 1:
        x, a = st["regs"][low], st["regs"][0]
        if mid == 0:
            out["c"] = int(x == 0xFF)
            result(low, x + 1)
        elif mid == 1:
            out["c"] = int(x == 0)
            result(low, x - 1)
        elif mid == 2:
            result(0, a & x)
        elif mid == 3:
            result(0, a | x)
        elif mid == 4:
            result(0, a ^ x)
        elif mid == 5:
            out["z"], out["c"] = int(a == x), int(a < x)
        elif mid == 6:
            out["c"] = a >> 7
            result(0, a << 1)
        else:
            out["c"] = a & 1
            result(0, a >> 1)
    elif cls == 2:
        taken = [True, st["z"] == 1, st["z"] == 0, st["c"] == 1,
                 st["c"] == 0][mid]
        cycles = 2 if (mid == 0 or not taken) else 3
        out["pc"] = (low << 8 | operand) if taken else two_byte
    elif op >> 4 == 0xC:
        cycles, out["pc"] = 2, two_byte
        result(op >> 1 & 7, operand)
    elif op >> 4 == 0xD:
        cycles = 2
        if op & 8:
            result(0, st["in_value"])
        else:
            out["writes"] = [(low, r[0])]
    elif op in (0xE0, 0xE1):
        cycles = 2 if op == 0xE0 else 3
        out["pc"] = out["stack"].pop() if out["stack"] else 0
        if op == 0xE1:
            out["ie"], out["z"], out["c"] = 1, st["saved_z"], st["saved_c"]
    elif op == 0xE4:
        out["c"] = 0
    elif op == 0xE5:
        out["c"] = 1
    elif op >> 3 == 0x1E:                      # CALL
        cycles, out["pc"] = 3, low << 8 | operand
        out["stack"].append(two_byte)
    else:
        assert op in (0xE2, 0xE3), f"{op:#04x} is not defined"
    return cycles, out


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


def random_state(rng, **over):
    st = dict(regs=[rng.randrange(256) for _ in range(8)],
              z=rng.randrange(2), c=rng.randrange(2), ie=rng.randrange(2),
              saved_z=rng.randrange(2), saved_c=rng.randrange(2),
              stack=[rng.randrange(2048) for _ in range(rng.randrange(1, 8))],
              in_value=rng.randrange(256))
    st.update(over)
    return st


@cocotb.test()
async def every_defined_opcode(dut):
    """All 206 defined opcodes: result, flags, PC, stack and cycle count,
    each with both flag polarities."""
    defined = [op for op in range(256) if op not in RESERVED]
    assert len(defined) == 206
    rng = random.Random(66)
    b = Bench(dut)
    for op in defined:
        for polarity in (0, 1):
            st = random_state(rng, z=polarity, c=polarity)
            await check_opcode(b, op, rng.randrange(256), st)


@cocotb.test()
async def boundary_values(dut):
    """Wraps, shift capture, compare outcomes and zero results."""
    rng = random.Random(1)
    b = Bench(dut)
    edges = (0x00, 0x01, 0x0F, 0x7F, 0x80, 0xFE, 0xFF)
    for value in edges:
        for field in range(8):
            for op in (0x40 | field, 0x48 | field):     # INC, DEC
                st = random_state(rng)
                st["regs"][field] = value
                await check_opcode(b, op, 0, st)
        for op in (0x70, 0x77, 0x78, 0x7F):             # SHL, SHR
            st = random_state(rng)
            st["regs"][0] = value
            await check_opcode(b, op, 0, st)
        for other in edges:                             # AND OR XOR CMP
            for op in (0x51, 0x59, 0x61, 0x69):
                st = random_state(rng)
                st["regs"][0], st["regs"][1] = value, other
                await check_opcode(b, op, 0, st)
        await check_opcode(b, 0xC0, value, random_state(rng))
        await check_opcode(b, 0xD8, 0, random_state(rng, in_value=value))


@cocotb.test()
async def inc_dec_exhaustive(dut):
    """All 256 operands through the prefix toggle chains, back to back."""
    b = Bench(dut)
    for op, step in ((0x40, 1), (0x48, -1)):
        await b.reset({0: [op] * 256})
        value = 0
        for _ in range(256):
            want = (value + step) & 0xFF
            wrapped = value == (0xFF if step == 1 else 0x00)
            await b.cycle()
            await b.settle()
            assert (b.reg(0), b.flags()[:2]) == (
                want, (int(want == 0), int(wrapped))), f"{op:#04x} {value}"
            value = want


@cocotb.test()
async def cmp_random_pairs(dut):
    rng = random.Random(2)
    b = Bench(dut)
    await b.reset({0: [0x69] * 2048})
    b.written.add(1)
    for i in range(2000):
        a = rng.randrange(256)
        r = a ^ (1 << i % 8) if i % 2 else rng.randrange(256)
        b.core.a.value, b.core.r0.value = a, r
        await b.cycle()
        await b.settle()
        assert b.flags()[:2] == (int(a == r), int(a < r)), f"CMP {a},{r}"


@cocotb.test()
async def pc_visits_every_address(dut):
    b, s = await booted(dut, {}, 2050)
    assert [x.pc for x in s] == [i % 2048 for i in range(2050)]


@cocotb.test()
async def dr0001_mask_cases(dut):
    b = Bench(dut)
    for op, a, z in ((0x51, 0x05, 0), (0x59, 0xAF, 0), (0x61, 0xAA, 0)):
        await b.reset({0: [0xC0, 0xA5, 0xC2, 0x0F, op]})
        await b.run(5)
        await b.settle()
        assert (b.reg(0), b.flags()[0]) == (a, z), f"{op:#04x}"


@cocotb.test()
async def register_file_independence(dut):
    """Write every register by immediate, then read each back through A."""
    values = [0x11 * (i + 1) ^ 0xA0 for i in range(8)]
    program = []
    for field, value in enumerate(values):
        program += [0xC0 | field << 1, value]
    program += list(range(0x01, 0x08))          # MOV A,R0 .. MOV A,R6
    b = Bench(dut)
    await b.reset({0: program})
    await b.run(16)
    await b.settle()
    assert [b.reg(i) for i in range(8)] == values
    for field in range(1, 8):
        await b.cycle()
        await b.settle()
        assert b.reg(0) == values[field]


@cocotb.test()
async def mov_r0_r0_before_any_write(dut):
    """DR-0007: MOV X,X reads X, so the scoreboard fails an unwritten one."""
    b = Bench(dut)
    await b.reset({0x000: [0x09]})                       # MOV R0,R0
    try:
        await b.cycle()
    except AssertionError as error:
        assert "reads R0 before writing it" in str(error), error
    else:
        raise AssertionError("MOV R0,R0 of an unwritten R0 was accepted")
    assert 1 not in b.written

    await Timer(1, unit="ns")                            # leave ReadOnly
    await b.reset({0x000: [0xC2, 0x37, 0x09]})           # MOV R0,#0x37 first
    await b.run(2)
    await b.settle()
    b.poke(z=1, c=1)
    await b.run(1)
    await b.settle()
    assert b.reg(1) == 0x37 and b.flags() == (1, 1, 0)


# -- return stack -------------------------------------------------------------

async def call_chain(dut, depth):
    """`depth` CALLs, block i at 0x100*(i % 8) + 0x10*i, then RETs."""
    b = Bench(dut)
    blocks = [0x000] + [0x100 * (i % 7 + 1) + 0x10 * i
                        for i in range(1, depth + 1)]
    image = {}
    for here, there in zip(blocks, blocks[1:]):
        # CALL there; RET (where the callee returns to)
        image[here] = [0xF0 | there >> 8, there & 0xFF, 0xE0]
    image[blocks[-1]] = [0xE0]
    await b.reset(image)
    await b.run(3 * depth)
    await b.settle()
    return b, [here + 2 for here in blocks[:-1]]


@cocotb.test()
async def stack_overflow_and_underflow(dut):
    """Nine pushes; the newest eight pop in reverse, the ninth gives 0."""
    b, returns = await call_chain(dut, 9)
    assert len(set(returns)) == 9
    stack = b.valid_stack()
    assert stack == {0: returns[8], **{i: returns[i] for i in range(1, 8)}}
    popped = []
    for _ in range(9):
        await b.run(2)
        await b.settle()
        popped.append(int(b.dut.prog_addr.value))
    assert popped == returns[:0:-1] + [0x000], popped
    assert b.valid_stack() == E
    # The stack stays usable after the empty pop (ROM 0x000 is CALL again).
    await b.run(3)
    await b.settle()
    assert list(b.valid_stack().values()) == [0x002]


async def underflow_then_push(dut, pop_opcode):
    """DR-0007: nine pushes and eight pops leave the index at entry 1; pop
    once more with `pop_opcode`, then CALL."""
    image = {0x000: [0xF0, 0x10]}                        # CALL 0x010
    for level in range(1, 9):
        image[level * 0x10] = [0xF0, (level + 1) * 0x10, 0xE0]   # CALL; RET
    image[0x010] = [0xF0, 0x20, pop_opcode]              # ninth pop
    image[0x090] = [0xE0]
    b = Bench(dut)
    await b.reset(image)
    await b.run(9 * 3 + 8 * 2)
    await b.settle()
    assert (int(b.dut.prog_addr.value), b.valid_stack()) == (0x012, E)
    await b.run_instruction()
    assert (int(b.dut.prog_addr.value), b.valid_stack()) == (0x000, E)
    await b.run_instruction()                            # CALL again
    assert b.valid_stack() == {1: 0x002}, b.valid_stack()


@cocotb.test()
async def ret_underflow_keeps_index(dut):
    await underflow_then_push(dut, 0xE0)


@cocotb.test()
async def rei_underflow_keeps_index(dut):
    await underflow_then_push(dut, 0xE1)


@cocotb.test()
async def rei_underflow(dut):
    b, s = await booted(dut, {0: [0x81, 0x00], 0x100: [0xE1]}, 6)
    assert (s[5].pc, s[5].byte, s[5].ie, s[5].stack) == (0, 0x81, 1, E)


@cocotb.test()
async def interrupt_interleaved_with_calls(dut):
    """Entry and CALL share one stack, including its ninth push."""
    b = Bench(dut)
    # CALL init / foreground: seven nested CALLs, then WAI.
    image = {0x000: [0xF0, 0x20, 0xF0, 0x30], 0x020: [0xE1]}
    for i in range(1, 7):
        image[0x20 + 0x10 * i] = [0xF0, 0x30 + 0x10 * i, 0xE0]
    image[0x090] = [0xE2, 0xE0]                          # WAI; RET
    image[0x700] = [0xF0, 0xA0, 0xE1]                    # CALL; REI
    image[0x0A0] = [0xE0]
    await b.reset(image)
    b.vectors = [0x00]
    await b.run(3 + 3 + 7 * 3 + 1)          # ... and fetch the WAI
    await b.settle()
    assert b.state() == WAIT and len(b.valid_stack()) == 7
    b.irq = True
    trace = await b.run(8)          # up to the helper's first fetch
    (i, pushed), = acks(trace)
    assert pushed == 0x091
    # Handler's CALL is the ninth push: it overwrites the oldest (0x004).
    await b.settle()
    assert int(b.dut.prog_addr.value) == 0x0A0
    stack = b.valid_stack()
    assert len(stack) == 8 and stack[0] == 0x702
    pops = []
    for _ in range(60):
        s = await b.cycle()
        if s.byte in (0xE0, 0xE1) and s.state == FETCH:
            await b.run(1 if s.byte == 0xE0 else 2)
            await b.settle()
            pops.append(int(b.dut.prog_addr.value))
            if pops[-1] == 0:
                break
    assert pops == [0x702, 0x091, 0x082, 0x072, 0x062, 0x052, 0x042,
                    0x032, 0x000], [hex(p) for p in pops]


# -- interrupts ---------------------------------------------------------------

async def initialised(dut, program, handler=(0xE1,), vector=0x00):
    """CALL init / REI bootstrap, then `program` from 0x002.  Returns with
    the CPU at the start of the first foreground fetch, IE set."""
    b = Bench(dut)
    await b.reset({0x000: [0xF0, 0x20] + list(program), 0x020: [0xE1],
                   0x700 | vector: list(handler)})
    b.vectors = [vector]
    await b.run(6)
    return b


@cocotb.test()
async def wai_enabled_and_masked(dut):
    b = await initialised(dut, [0xE2])
    s = await b.run(6)
    assert [x.state for x in s[1:]] == [WAIT] * 5
    assert all((x.pc, x.byte) == (0x003, None) for x in s[1:])
    b.irq = True
    s = await b.run(6)                 # E0, E1, E2, ACK, redirect, fetch
    assert [x.state for x in s[:4]] == [WAIT, WAIT, WAIT, ACK]
    assert (s[5].pc, s[5].stack) == (0x700, {0: 0x003})
    b = Bench(dut)                     # IE = 0: waits until reset
    await b.reset({0: [0xE2]})
    b.irq = True
    s = await b.run(20)
    assert all((x.state, x.pc, x.ack) == (WAIT, 1, 0) for x in s[1:])


@cocotb.test()
async def cmp_branch_survives_interrupt(dut):
    """Interrupt between CMP and its branch; the handler changes Z and C."""
    # LDA A,#1; MOV R0,#2; CMP A,R0 (C=1); JC 0x300
    b = await initialised(dut, [0xC0, 1, 0xC2, 2, 0x69, 0x9B, 0x00],
                          handler=(0xC0, 0, 0xE4, 0xE1))
    await b.run(2)
    b.irq = True                       # E0 at the MOV; accept after CMP
    trace = await b.run(30)
    (i, pushed), = acks(trace)
    assert pushed == 0x007
    jc = fetch_of(trace, 0x007)[0]
    assert (trace[jc].c, trace[jc].z) == (1, 0)
    assert fetch_of(trace, 0x300), "restored carry did not take the branch"


@cocotb.test()
async def entry_bound_across_request_phases(dut):
    """E0 to first handler fetch is at most 8 periods, whatever is running."""
    # LDA, INC, OUT, IN, CALL, taken JMP loop; RET at 0x040
    program = [0xC0, 5, 0x40, 0xD1, 0xD9, 0xF0, 0x40, 0x9B, 0x02,
               0x80, 0x02]
    worst = 0
    for phase in range(24):
        b = Bench(dut)
        await b.reset({0: [0xF0, 0x20] + program, 0x020: [0xE1],
                       0x040: [0xE0], 0x700: [0xE1]})
        b.vectors = [0x00]
        b.in_data[1] = [0x55] * 20
        await b.run(6 + phase)
        b.irq = True
        e0 = b.n + 1
        for _ in range(20):
            s = await b.cycle()
            if s.pc == 0x700 and s.byte is not None:
                break
        else:
            raise AssertionError(f"phase {phase}: no handler fetch")
        elapsed = s.n - 1 - e0          # edges from E0 to the fetch's start
        assert 4 <= elapsed <= 8, f"phase {phase}: {elapsed}"
        worst = max(worst, elapsed)
    cocotb.log.info("worst E0-to-fetch: %d periods", worst)


@cocotb.test()
async def pulse_masked_is_lost_and_level_reenters(dut):
    b = Bench(dut)
    await b.reset({0: [NOP] * 4 + [0xF0, 0x20], 0x020: [0xE1],
                   0x700: [0xE1]})
    b.irq = True                        # pulse while IE=0
    await b.run(2)
    b.irq = False
    s = await b.run(20)
    assert not any(x.ack for x in s), "withdrawn pulse was remembered"
    # A level held through ACK and REI is eligible again at once.
    await b.reset()
    b.vectors = [0x00, 0x00]
    b.irq = True
    trace = []
    for _ in range(30):
        trace.append(await b.cycle())
        if b.vectors:
            b.irq = True                # keep holding until the second ACK
    (a1, p1), (a2, p2) = acks(trace)
    assert p1 == p2 == 0x006
    # ACK, redirect, three REI cycles, then ACK again: no foreground fetch.
    assert a2 - a1 == 5, a2 - a1


# -- ports --------------------------------------------------------------------

@cocotb.test()
async def every_out_port_and_repeats(dut):
    program, want, value = [], [], 0x10
    for port in range(8):
        program += [0xC0, value, 0xD0 | port, 0xD0 | port]
        want += [(port, value)] * 2
        value = (value + 0x1D) & 0xFF
    b = Bench(dut)
    await b.reset({0: program})
    s = await b.run(8 * 6)
    assert b.writes == want
    for x, y in zip(s, s[1:]):
        assert not (x.strobe and y.strobe), "no inactive edge between writes"


@cocotb.test()
async def every_in_port_and_turnarounds(dut):
    """IN on every port, same-port and adjacent-port pairs, OUT between."""
    ports = [p for p in range(8) for _ in (0, 1)] + [3, 6, 1, 7, 0]
    program = [0xD8 | p for p in ports] + [0xD2, 0xDA, 0xD2]
    b = Bench(dut)
    await b.reset({0: program})
    rng = random.Random(3)
    sent = []
    for p in ports + [2]:
        value = rng.randrange(256)
        sent.append(value)
        b.in_data[p].append(value)
    for p, value in zip(ports, sent):
        s = await b.run(2)
        assert [x.select for x in s] == [1 << p] * 2, f"IN #{p}"
        assert [x.owner for x in s] == [None, f"per{p}"]
        await b.settle()
        assert (b.reg(0), b.flags()[0]) == (value, int(value == 0))
    await b.run(6)
    assert b.writes == [(2, sent[-2]), (2, sent[-1])]
    # Same-port pairs: select never drops between the two reads.
    select_log = [v for _, v in b.monitor.select_changes]
    # Zero is allowed between different ports. A drop inside a pair repeats
    # that port in the nonzero transition log.
    selected = [value for value in select_log if value]
    assert selected[:9] == [1 << p for p in (*range(8), ports[16])], (
        f"select dropped or glitched across same-port reads: {selected}")


@cocotb.test()
async def bus_monitor_reports_equal_value_second_driver(dut):
    """Negative control: a second driver presenting the same byte."""
    b = Bench(dut)
    await b.reset({0: [0xC0, 0xA5, 0xD0]})
    await b.run(3)
    assert not b.monitor.violations
    b.auto_check = False
    b.dut.spare_do.value = 0xA5
    b.dut.spare_oe.value = 1
    s = await b.cycle()                 # OUT cycle 2
    b.dut.spare_oe.value = 0
    assert s.bus == 0xA5, "equal drivers must leave the value clean"
    assert any("two bus drivers" in v for v in b.monitor.violations), \
        "monitor missed a second driver with equal data"

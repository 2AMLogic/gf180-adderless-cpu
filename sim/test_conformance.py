"""Every defined opcode with its cycle count, and the boundary cases."""
import unittest

from adderless_sim import (BusContention, BusError, Cpu, UnwrittenRead,
                           is_reserved)
from simtest import (CLC, NOP, REI, RET, STC, WAI, alu, branch, call, cpu, ldi,
                     stack, step_instruction)

VALUES = (0x00, 0x01, 0x0F, 0x55, 0x80, 0xA5, 0xFE, 0xFF)


def run_one(op, operand=0x45, a=0xA5, regs=None, z=0, c=0, bench=None):
    """Execute the opcode at 0x000 from a preset state; return (dut, rows)."""
    dut = cpu({0x000: [op, operand]}, **(bench or {}))
    dut.a, dut.z, dut.c = a, z, c
    dut.r = list(regs) if regs else [0x10 + i for i in range(7)]
    return dut, step_instruction(dut)


def expect(op, operand, a, regs, z, c):
    """(cycles, pc, a, regs, z, c) per DR-0001, spelled out per opcode."""
    slots = [a] + list(regs)
    cycles, pc = 1, 1
    major, mid, low = op >> 6, (op >> 3) & 7, op & 7
    if major == 0:
        slots[mid] = slots[low]
    elif major == 1:
        value = slots[low]
        if mid == 0:
            slots[low] = 0x00 if value == 0xFF else value + 1
            z, c = int(slots[low] == 0), int(value == 0xFF)
        elif mid == 1:
            slots[low] = 0xFF if value == 0x00 else value - 1
            z, c = int(slots[low] == 0), int(value == 0x00)
        elif mid in (2, 3, 4):
            slots[0] = {2: a & value, 3: a | value, 4: a ^ value}[mid]
            z = int(slots[0] == 0)
        elif mid == 5:
            z, c = int(a == value), int(a < value)
        elif mid == 6:
            slots[0] = int(format(a, "08b")[1:] + "0", 2)
            z, c = int(slots[0] == 0), int(format(a, "08b")[0])
        else:
            slots[0] = int("0" + format(a, "08b")[:-1], 2)
            z, c = int(slots[0] == 0), int(format(a, "08b")[-1])
    elif major == 2:
        cycles, pc = 2, 2
        target = low << 8 | operand
        taken = {0: True, 1: z == 1, 2: z == 0, 3: c == 1, 4: c == 0}[mid]
        if taken:
            cycles, pc = (2 if mid == 0 else 3), target
    elif op >> 4 == 0xC:
        cycles, pc = 2, 2
        slots[(op >> 1) & 7] = operand
        z = int(operand == 0)
    elif op >> 4 == 0xD:
        cycles = 2
        if op & 8:
            slots[0] = operand
            z = int(operand == 0)
    elif op >> 4 == 0xF:
        cycles, pc = 3, low << 8 | operand
    elif op == RET:
        cycles, pc = 2, 0
    elif op == REI:
        cycles, pc, z, c = 3, 0, 0, 0
    elif op == CLC:
        c = 0
    elif op == STC:
        c = 1
    return cycles, pc, slots[0], slots[1:], z, c


class EveryOpcode(unittest.TestCase):
    def test_all_206_defined_opcodes(self):
        defined = [op for op in range(256) if not is_reserved(op)]
        self.assertEqual(len(defined), 206)
        for op in defined:
            for a in VALUES:
                for z, c in ((0, 0), (0, 1), (1, 0), (1, 1)):
                    regs = [0x00, 0x01, 0x7F, 0x80, 0xA5, 0xFE, 0xFF]
                    bench = {"ports": {op & 7: 0x45}} if op >> 3 == 0x1B else None
                    dut, rows = run_one(op, a=a, regs=regs, z=z, c=c, bench=bench)
                    got = (len(rows), dut.pc, dut.a, dut.r, dut.z, dut.c)
                    with self.subTest(op=hex(op), a=a, z=z, c=c):
                        self.assertEqual(got, expect(op, 0x45, a, regs, z, c))
                        self.assertEqual(dut.halt, 0)
                        self.assertEqual(dut.ie, int(op == REI))

    def test_every_register_field_and_value(self):
        for field in range(8):
            for value in range(256):
                dut = cpu({0x000: ldi(field, value)})
                self.assertEqual(len(step_instruction(dut)), 2)
                slots = [dut.a] + dut.r
                self.assertEqual(slots[field], value)
                self.assertEqual(dut.z, int(value == 0))

    def test_out_and_in_on_every_port(self):
        for port in range(8):
            dut, rows = run_one(0xD0 | port, a=0x3C)
            self.assertEqual(
                [(r["strobe"], r["select"], r["bus_owner"], r["bus"]) for r in rows],
                [(0, 0, None, None), (1 << port, 0, "cpu", 0x3C)])
            dut, rows = run_one(0xD8 | port, bench={"ports": {port: 0x00}})
            self.assertEqual(
                [(r["strobe"], r["select"], r["bus_owner"], r["bus"]) for r in rows],
                [(0, 1 << port, None, None), (0, 1 << port, f"port{port}", 0)])
            self.assertEqual((dut.a, dut.z), (0, 1))

    def test_consecutive_transfers(self):
        dut = cpu({0x000: [0xDA, 0xDA, 0xDB, 0xD2, 0xD2]},
                  ports={2: [0x11, 0x22], 3: 0x33})
        rows = dut.run(10)
        self.assertEqual([r["select"] for r in rows], [4, 4, 4, 4, 8, 8, 0, 0, 0, 0])
        self.assertEqual([r["strobe"] for r in rows], [0] * 7 + [4, 0, 4])
        self.assertEqual([r["bus"] for r in rows],
                         [None, 0x11, None, 0x22, None, 0x33, None, 0x33, None, 0x33])


class Boundaries(unittest.TestCase):
    def check(self, op, a, want, z, c, regs=None):
        dut, _ = run_one(op, a=a, regs=regs)
        self.assertEqual((dut.a, dut.z, dut.c), (want, z, c))

    def test_inc_dec_wrap(self):
        self.check(alu(0), 0xFF, 0x00, z=1, c=1)
        self.check(alu(1), 0x00, 0xFF, z=0, c=1)

    def test_shifts_capture_lost_bit(self):
        self.check(alu(6), 0x80, 0x00, z=1, c=1)
        self.check(alu(6), 0x41, 0x82, z=0, c=0)
        self.check(alu(7), 0x01, 0x00, z=1, c=1)
        self.check(alu(7), 0x82, 0x41, z=0, c=0)

    def test_cmp_less_equal_greater(self):
        regs = [0x80] * 7
        self.check(alu(5, 1), 0x7F, 0x7F, z=0, c=1, regs=regs)
        self.check(alu(5, 1), 0x80, 0x80, z=1, c=0, regs=regs)
        self.check(alu(5, 1), 0x81, 0x81, z=0, c=0, regs=regs)

    def test_dr0001_mask_cases(self):
        for op, final in ((0x51, 0x05), (0x59, 0xAF), (0x61, 0xAA)):
            dut = cpu({0x000: ldi(0, 0xA5) + [0xC2, 0x0F, op]})
            dut.run(5)
            self.assertEqual((dut.a, dut.z), (final, 0))

    def test_extreme_branch_targets(self):
        for target in (0x000, 0x7FF):
            dut = cpu({0x100: branch(0, target), 0x000: branch(0, 0x100)})
            dut.run(4)
            self.assertEqual(dut.pc, target)


class BranchesCallsReturns(unittest.TestCase):
    def test_conditional_branches_cycle_by_cycle(self):
        cases = [(1, "z", 1), (2, "z", 0), (3, "c", 1), (4, "c", 0)]
        for ccc, flag, taken_value in cases:
            for value in (0, 1):
                with self.subTest(ccc=ccc, value=value):
                    dut = cpu({0x000: branch(ccc, 0x345)})
                    setattr(dut, flag, value)
                    rows = dut.run(4)
                    got = [(r["pc"], r["consume"]) for r in rows]
                    if value == taken_value:
                        self.assertEqual(got, [(0, 1), (1, 1), (2, 0), (0x345, 1)])
                    else:
                        self.assertEqual(got[:3], [(0, 1), (1, 1), (2, 1)])

    def test_jmp_and_call_with_entries_present(self):
        dut = cpu({0x000: call(0x010), 0x010: branch(0, 0x020),
                   0x020: call(0x030)})
        dut.run(3 + 2)
        self.assertEqual((dut.pc, dut.stack), (0x020, stack(0x002)))
        rows = dut.run(3)
        self.assertEqual([r["stack"] for r in rows], [stack(0x002)] * 3)
        self.assertEqual((dut.pc, dut.stack), (0x030, stack(0x002, 0x022)))

    def test_ret_with_several_entries_and_none(self):
        dut = cpu({0x000: call(0x010), 0x010: call(0x020), 0x020: [RET],
                   0x012: [RET], 0x002: [RET]})
        dut.run(6)
        for pc, entries in ((0x012, stack(0x002)), (0x002, stack()), (0x000, stack())):
            rows = step_instruction(dut)
            self.assertEqual([r["consume"] for r in rows], [1, 0])
            self.assertEqual((dut.pc, dut.stack), (pc, entries))

    def test_nine_pushes_and_nine_pops(self):
        chunks = {0x000: call(0x010)}
        for level in range(1, 9):
            chunks[level * 0x10] = call((level + 1) * 0x10)
        for level in range(1, 10):
            chunks.setdefault(level * 0x10, [])
            chunks[level * 0x10 + 2] = [RET]
        chunks[0x090] = [RET]
        dut = cpu(chunks)
        returns = [0x002] + [level * 0x10 + 2 for level in range(1, 9)]
        for _ in returns:
            step_instruction(dut)
        # the ninth push wrapped onto entry 0 and lost the oldest return
        self.assertEqual(dut.stack, [returns[8]] + returns[1:8])
        popped = []
        for _ in range(9):
            self.assertEqual(len(step_instruction(dut)), 2)
            popped.append(dut.pc)
        self.assertEqual(popped, returns[:0:-1] + [0x000])
        self.assertEqual(dut.stack, stack())

    def test_push_after_empty_pop_fills_the_same_entry(self):
        """DR-0007: nine pushes and eight pops leave the index at entry 1."""
        for name, pop in (("RET", RET), ("REI", REI)):
            chunks = {0x000: call(0x010)}
            for level in range(1, 9):
                chunks[level * 0x10] = call((level + 1) * 0x10)
                chunks[level * 0x10 + 2] = [RET]
            chunks[0x012] = [pop]  # runs ninth, on the empty stack
            chunks[0x090] = [RET]
            dut = cpu(chunks)
            for _ in range(9 + 8):
                step_instruction(dut)
            self.assertEqual((dut.pc, dut.stack), (0x012, stack()))
            step_instruction(dut)
            with self.subTest(pop=name):
                self.assertEqual((dut.pc, dut.stack), (0x000, stack()))
                step_instruction(dut)  # CALL at 0x000 again
                self.assertEqual(dut.stack, stack(None, 0x002))


class Refusals(unittest.TestCase):
    """Negative controls: the simulator must refuse, not carry on."""

    def test_unwritten_register_reads(self):
        for field in range(1, 8):
            readers = [field, 0x00 | field << 3 | field]
            readers += [alu(ooo, field) for ooo in range(6)]
            for op in readers:
                with self.subTest(op=hex(op)), self.assertRaises(UnwrittenRead):
                    step_instruction(cpu({0x000: [op]}))

    def test_mov_r0_r0_before_any_write(self):
        """DR-0007: MOV X,X reads X; once written it changes nothing."""
        with self.assertRaises(UnwrittenRead):
            step_instruction(cpu({0x000: [0x09]}))
        dut = cpu({0x000: ldi(1, 0x37) + [0x09]})
        step_instruction(dut)
        dut.z, dut.c = 1, 1
        self.assertEqual(len(step_instruction(dut)), 1)
        self.assertEqual((dut.r[0], dut.z, dut.c), (0x37, 1, 1))

    def test_written_register_reads_and_reset_forgets(self):
        dut = cpu({0x000: ldi(3, 7) + [3]})  # MOV A,R2
        dut.run(3)
        self.assertEqual(dut.a, 7)
        dut.reset(cpu({0x000: [3]}).image)
        with self.assertRaises(UnwrittenRead):
            dut.step()

    def assertContention(self, dut, cycles):
        with self.assertRaises(BusContention):
            dut.run(cycles)

    def test_second_driver_with_the_same_value(self):
        # against the CPU in OUT cycle 2
        self.assertContention(cpu({0x000: ldi(0, 0x5A) + [0xD1]},
                                  extra=lambda n: {"port1": 0x5A} if n == 4 else {}), 4)
        # against a selected peripheral in IN cycle 2
        self.assertContention(cpu({0x000: [0xD9]}, ports={1: 0x5A},
                                  extra=lambda n: {"port2": 0x5A} if n == 2 else {}), 2)
        # two peripherals in a cycle that has no transfer
        self.assertContention(cpu({}, extra=lambda n: {"port1": 1, "port2": 1}), 1)
        # a duplicate of the controller during ACK
        dut = cpu({0x000: call(0x010), 0x010: [REI]}, requests=[(1, 0x20)],
                  extra=lambda n: {"irqc": 0x20} if n == 7 else {})
        self.assertContention(dut, 7)

    def test_missing_or_unassigned_driver(self):
        with self.assertRaises(BusError):
            cpu({0x000: [0xD9]}).run(2)  # nobody answers IN
        with self.assertRaises(BusError):
            cpu({}, extra=lambda n: {"port0": 0}).step()  # drives unasked

    def test_image_size(self):
        with self.assertRaises(ValueError):
            Cpu(bytes(2047))


class Wai(unittest.TestCase):
    def test_masked_wai_waits_until_reset(self):
        dut = cpu({0x000: [WAI]}, irq=lambda n: True)
        rows = dut.run(30)
        self.assertEqual({(r["pc"], r["consume"], r["ack"]) for r in rows[1:]},
                         {(1, 0, 0)})
        dut.reset()
        self.assertEqual(dut.step()["byte"], WAI)


if __name__ == "__main__":
    unittest.main()

"""The expected traces of DR-0005, with the rows written out from the record."""
import unittest

from simtest import (CLC, NOP, REI, RET, STC, branch, call, cpu, stack)

EMPTY = stack()


class TraceTable(unittest.TestCase):
    def assertRows(self, rows, fields, expected):
        actual = [tuple(row[name] for name in fields) for row in rows]
        for number, (got, want) in enumerate(zip(actual, expected)):
            self.assertEqual(got, want, f"row {number} (cycle {rows[number]['cycle']}), {fields}")
        self.assertEqual(len(actual), len(expected))


class ControlFlowImages(TraceTable):
    FIELDS = ("pc", "addr", "byte", "consume", "stack")

    def test_taken_jz(self):
        dut = cpu({0x000: [0xC0, 0x00, 0x80, 0x10], 0x010: [0x8B, 0x45],
                   0x345: [0xE3]})
        rows = dut.run(8)
        self.assertEqual([r["cycle"] for r in rows], list(range(1, 9)))
        self.assertRows(rows[:4], self.FIELDS, [  # the Z=1 setup
            (0x000, 0x000, 0xC0, 1, EMPTY),
            (0x001, 0x001, 0x00, 1, EMPTY),
            (0x002, 0x002, 0x80, 1, EMPTY),
            (0x003, 0x003, 0x10, 1, EMPTY),
        ])
        self.assertRows(rows[4:], self.FIELDS, [
            (0x010, 0x010, 0x8B, 1, EMPTY),
            (0x011, 0x011, 0x45, 1, EMPTY),
            (0x012, 0x012, None, 0, EMPTY),
            (0x345, 0x345, 0xE3, 1, EMPTY),
        ])
        self.assertEqual({(r["z"], r["ie"]) for r in rows[4:]}, {(1, 0)})

    def test_wrapping_call_and_ret(self):
        dut = cpu({0x000: [0xE3, 0xC0, 0x00, 0x87, 0xFF], 0x3E3: [0xE0],
                   0x7FF: [0xF3]})
        rows = dut.run(11)
        self.assertEqual((rows[5]["z"], rows[5]["ie"], rows[5]["stack"]), (1, 0, EMPTY))
        self.assertRows(rows[5:], self.FIELDS, [
            (0x7FF, 0x7FF, 0xF3, 1, EMPTY),
            (0x000, 0x000, 0xE3, 1, EMPTY),
            (0x001, 0x001, None, 0, EMPTY),
            (0x3E3, 0x3E3, 0xE0, 1, stack(0x001)),
            (0x3E4, 0x3E4, None, 0, stack(0x001)),
            # entry 0 invalid and PC 0x001 together
            (0x001, 0x001, 0xC0, 1, EMPTY),
        ])

    def test_rei(self):
        dut = cpu({0x000: [0xF0, 0x10, 0xE3], 0x010: [0xE1]})
        rows = dut.run(7)
        self.assertRows(rows[3:], self.FIELDS + ("ie",), [
            (0x010, 0x010, 0xE1, 1, stack(0x002), 0),
            (0x011, 0x011, None, 0, stack(0x002), 0),
            (0x011, 0x011, None, 0, EMPTY, 0),
            (0x002, 0x002, 0xE3, 1, EMPTY, 1),
        ])


class HandlerHelperPrograms(TraceTable):
    """Foreground CALL 0x010, NOP, STC, JC 0x020; helper returns RET or REI."""

    FIELDS = ("addr", "byte", "c", "ie", "saved_c", "ack", "stack")

    COMMON = [
        # bootstrap CALL 0x010 and REI; E0 of request 1 closes cycle 6
        (0x000, 0xF0, 0, 0, 0, 0, EMPTY),
        (0x001, 0x10, 0, 0, 0, 0, EMPTY),
        (0x002, None, 0, 0, 0, 0, EMPTY),
        (0x010, 0xE1, 0, 0, 0, 0, stack(0x002)),
        (0x011, None, 0, 0, 0, 0, stack(0x002)),
        (0x011, None, 0, 0, 0, 0, EMPTY),
        (0x002, 0xE3, 0, 1, 0, 0, EMPTY),      # NOP, E1
        (0x003, 0xE5, 0, 1, 0, 0, EMPTY),      # STC, E2
        (0x004, None, 1, 0, 1, 1, EMPTY),      # ACK
        (0x004, None, 1, 0, 1, 0, stack(0x004)),  # redirect
        (0x710, 0xF7, 1, 0, 1, 0, stack(0x004)),  # CALL 0x730
        (0x711, 0x30, 1, 0, 1, 0, stack(0x004)),
        (0x712, None, 1, 0, 1, 0, stack(0x004)),
    ]

    def run_program(self, helper, cycles):
        dut = cpu({
            0x000: call(0x010) + [NOP, STC] + branch(3, 0x020),
            0x010: [REI],
            0x710: call(0x730) + [CLC, REI],
            0x720: [REI],
            0x730: [helper],
        }, requests=[(6, 0x10), (15, 0x20)])  # 15 closes helper cycle 2
        rows = dut.run(cycles)
        for row in rows:
            if row["ack"]:
                self.assertEqual(row["bus_owner"], "irqc")
        self.assertEqual(sum(r["ack"] for r in rows), 2)
        self.assertEqual(dut.env.requests, [])
        return rows

    def test_helper_ret(self):
        rows = self.run_program(RET, 29)
        self.assertRows(rows, self.FIELDS, self.COMMON + [
            (0x730, 0xE0, 1, 0, 1, 0, stack(0x004, 0x712)),  # RET
            (0x731, None, 1, 0, 1, 0, stack(0x004, 0x712)),  # E0 of request 2
            (0x712, 0xE4, 1, 0, 1, 0, stack(0x004)),   # CLC
            (0x713, 0xE1, 0, 0, 1, 0, stack(0x004)),   # outer REI
            (0x714, None, 0, 0, 1, 0, stack(0x004)),
            (0x714, None, 0, 0, 1, 0, EMPTY),
            (0x004, None, 1, 0, 1, 1, EMPTY),          # immediate re-entry
            (0x004, None, 1, 0, 1, 0, stack(0x004)),   # ACK pushed 0x004
            (0x720, 0xE1, 1, 0, 1, 0, stack(0x004)),   # second REI
            (0x721, None, 1, 0, 1, 0, stack(0x004)),
            (0x721, None, 1, 0, 1, 0, EMPTY),
            (0x004, 0x98, 1, 1, 1, 0, EMPTY),          # JC, 3 cycles
            (0x005, 0x20, 1, 1, 1, 0, EMPTY),
            (0x006, None, 1, 1, 1, 0, EMPTY),
            (0x020, 0xE3, 1, 1, 1, 0, EMPTY),
            (0x021, 0xE3, 1, 1, 1, 0, EMPTY),
        ])

    def test_helper_early_rei(self):
        rows = self.run_program(REI, 29)
        self.assertRows(rows, self.FIELDS, self.COMMON + [
            (0x730, 0xE1, 1, 0, 1, 0, stack(0x004, 0x712)),  # early REI
            (0x731, None, 1, 0, 1, 0, stack(0x004, 0x712)),  # E0 of request 2
            (0x731, None, 1, 0, 1, 0, stack(0x004)),
            (0x712, 0xE4, 1, 1, 1, 0, stack(0x004)),   # CLC retires at E2
            (0x713, None, 0, 0, 0, 1, stack(0x004)),   # saved C overwritten
            (0x713, None, 0, 0, 0, 0, stack(0x004, 0x713)),
            (0x720, 0xE1, 0, 0, 0, 0, stack(0x004, 0x713)),  # second REI
            (0x721, None, 0, 0, 0, 0, stack(0x004, 0x713)),
            (0x721, None, 0, 0, 0, 0, stack(0x004)),
            (0x713, 0xE1, 0, 1, 0, 0, stack(0x004)),   # outer REI again
            (0x714, None, 0, 1, 0, 0, stack(0x004)),
            (0x714, None, 0, 1, 0, 0, EMPTY),
            (0x004, 0x98, 0, 1, 0, 0, EMPTY),          # JC, 2 cycles
            (0x005, 0x20, 0, 1, 0, 0, EMPTY),
            (0x006, 0xE3, 0, 1, 0, 0, EMPTY),
            (0x007, 0xE3, 0, 1, 0, 0, EMPTY),
        ])


class BackToBackPorts(TraceTable):
    def test_out_then_in(self):
        dut = cpu({0x000: [0xC0, 0xA5, 0xD3, 0xDD, 0xE3]}, ports={5: 0x00})
        rows = dut.run(7)
        self.assertRows(rows[2:], (
            "pc", "addr", "byte", "consume", "strobe", "select",
            "bus_owner", "bus", "a", "z"), [
            (0x002, 0x002, 0xD3, 1, 0x00, 0x00, None, None, 0xA5, 0),
            (0x003, 0x003, None, 0, 0x08, 0x00, "cpu", 0xA5, 0xA5, 0),
            (0x003, 0x003, 0xDD, 1, 0x00, 0x20, None, None, 0xA5, 0),
            (0x004, 0x004, None, 0, 0x00, 0x20, "port5", 0x00, 0xA5, 0),
            (0x004, 0x004, 0xE3, 1, 0x00, 0x00, None, None, 0x00, 1),
        ])
        for row in rows:
            self.assertEqual((row["ack"], row["c"], row["ie"], row["stack"]),
                             (0, 0, 0, EMPTY))


RESERVED = ([0x80 | ccc << 3 | aaa for ccc in (5, 6, 7) for aaa in range(8)]
            + [0xC1 | rrr << 1 for rrr in range(8)]
            + list(range(0xE6, 0xF0))
            + list(range(0xF8, 0x100)))


class ReservedOpcodes(TraceTable):
    FIELDS = ("pc", "addr", "halt", "byte", "consume")
    STATE = ("a", "r", "z", "c", "ie", "stack", "strobe", "select", "ack",
             "bus_owner", "bus")

    def test_the_fifty_reserved_bytes(self):
        self.assertEqual(len(set(RESERVED)), 50)
        for op in RESERVED:
            with self.subTest(op=hex(op)):
                rows = cpu({0x000: [op, 0xE3]}).run(12)
                self.assertRows(rows, self.FIELDS, [
                    (0x000, 0x000, 0, op, 1),
                ] + [(0x001, 0x001, 1, None, 0)] * 11)
                for row in rows:
                    self.assertEqual(
                        [row[f] for f in self.STATE],
                        [0, [None] * 7, 0, 0, 0, EMPTY, 0, 0, 0, None, None])

    def test_reserved_byte_at_top_of_rom(self):
        for op in RESERVED:
            with self.subTest(op=hex(op)):
                rows = cpu({0x000: [0x87, 0xFF], 0x7FF: [op]}).run(8)
                self.assertRows(rows, self.FIELDS, [
                    (0x000, 0x000, 0, 0x87, 1),
                    (0x001, 0x001, 0, 0xFF, 1),
                    (0x7FF, 0x7FF, 0, op, 1),
                ] + [(0x000, 0x000, 1, None, 0)] * 5)

    def test_reserved_value_as_operand_is_data(self):
        for op in RESERVED:
            with self.subTest(op=hex(op)):
                dut = cpu({0x000: [0xC0, op, 0x80, op], op: [0xE3]})
                rows = dut.run(5)
                self.assertEqual((dut.a, dut.halt), (op, 0))
                self.assertEqual((rows[4]["pc"], rows[4]["byte"]), (op, 0xE3))

    IRQ_PREFIX = {0x000: [0xF0, 0x10, 0xE3, 0xF8, 0xE3], 0x010: [0xE1]}

    def test_halt_wins_over_eligible_irq(self):
        # E0 = REI retirement (closes cycle 6), so the illegal fetch is E2.
        dut = cpu(self.IRQ_PREFIX, irq=lambda cycle: cycle >= 6)
        rows = dut.run(40)
        self.assertEqual((rows[7]["byte"], rows[7]["ie"]), (0xF8, 1))
        for row in rows[8:]:
            self.assertEqual(
                (row["halt"], row["pc"], row["addr"], row["consume"],
                 row["ack"], row["stack"]),
                (1, 0x004, 0x004, 0, 0, EMPTY))
        dut.reset()
        self.assertEqual((dut.halt, dut.pc), (0, 0))
        dut.env.irq = None
        dut.reset(cpu({}).image)
        self.assertRows(dut.run(2), self.FIELDS, [
            (0x000, 0x000, 0, 0xE3, 1), (0x001, 0x001, 0, 0xE3, 1)])

    def test_legal_counterpart_enters(self):
        chunks = dict(self.IRQ_PREFIX)
        chunks[0x000] = [0xF0, 0x10, 0xE3, 0xE3, 0xE3]
        rows = cpu(chunks, requests=[(6, 0x42)]).run(11)
        self.assertRows(rows[6:], (
            "pc", "byte", "ie", "ack", "bus_owner", "bus", "stack"), [
            (0x002, 0xE3, 1, 0, None, None, EMPTY),     # closes at E1
            (0x003, 0xE3, 1, 0, None, None, EMPTY),     # closes at E2
            (0x004, None, 0, 1, "irqc", 0x42, EMPTY),   # ACK, closes at E3
            (0x004, None, 0, 0, None, None, stack(0x004)),  # closes at E4
            (0x742, 0xE3, 0, 0, None, None, stack(0x004)),
        ])
        # E0 closes cycle 6; the handler fetch starts after edge 10.
        self.assertEqual((rows[10]["cycle"] - 1) - 6, 4)


if __name__ == "__main__":
    unittest.main()

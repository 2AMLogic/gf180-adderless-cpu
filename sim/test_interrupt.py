"""DR-0004 entry and return timing, every instruction class and vector."""
import unittest

from simtest import (CLC, NOP, REI, RET, STC, WAI, alu, branch, call, cpu, ldi,
                     stack)

# Foreground code at 0x100, by instruction class.  Reached with IE=1, R0 written,
# Z=0, C=0, and one return entry (0x002) on the stack.
CLASSES = {
    "mov": [0x08],
    "group": [alu(0)],
    "shift": [alu(6)],
    "cmp": [alu(5, 1)],
    "jmp": branch(0, 0x180),
    "branch_taken": branch(2, 0x180),
    "branch_untaken": branch(1, 0x180),
    "mov_imm": ldi(0, 0x12),
    "out": [0xD0],
    "in": [0xD8],
    "ret": [RET],
    "rei": [REI],
    "wai": [WAI],
    "nop": [NOP],
    "clc": [CLC],
    "stc": [STC],
    "call": call(0x180),
}


# PC an interrupt at that instruction's boundary must push.
RESUME = {
    "mov": 0x101, "group": 0x101, "shift": 0x101, "cmp": 0x101, "jmp": 0x180,
    "branch_taken": 0x180, "branch_untaken": 0x102, "mov_imm": 0x102,
    "out": 0x101, "in": 0x101, "ret": 0x002, "rei": 0x002, "wai": 0x101,
    "nop": 0x101, "clc": 0x101, "stc": 0x101, "call": 0x180,
}


def bootstrap(body):
    # CALL 0x020; 0x020: MOV R0,#1, CALL 0x028; 0x028: REI -> 0x024: JMP 0x100
    return {0x000: call(0x020), 0x020: ldi(1, 1) + call(0x028),
            0x028: [REI], 0x024: branch(0, 0x100), 0x100: body}


def handler_fetch_edge(rows):
    """Edge starting the first handler fetch (row n starts after edge n-1)."""
    for row in rows:
        if 0x700 <= row["pc"] and row["consume"]:
            return row["cycle"] - 1
    return None


class Entry(unittest.TestCase):
    def test_every_class_and_request_phase(self):
        worst = 0
        for name, body in CLASSES.items():
            # first cycle after the bootstrap REI retires with IE=1
            probe = cpu(bootstrap(body), ports={0: 0})
            start = next(r["cycle"] for r in probe.run(20) if r["ie"])
            for e0 in range(start, start + 10):
                with self.subTest(cls=name, e0=e0):
                    dut = cpu(bootstrap(body), requests=[(e0, 0x00)], ports={0: 0})
                    rows = dut.run(e0 + 12)
                    fetch = handler_fetch_edge(rows)
                    self.assertIsNotNone(fetch)
                    elapsed = fetch - e0
                    worst = max(worst, elapsed)
                    self.assertLessEqual(elapsed, 8)
                    self.assertGreaterEqual(elapsed, 4)
                    ack = [r for r in rows if r["ack"]]
                    self.assertEqual(len(ack), 1)
                    self.assertEqual(ack[0]["ie"], 0)
                    after = rows[ack[0]["cycle"]]
                    self.assertIn(ack[0]["pc"], after["stack"])
                    if e0 == start:  # eligible on the class's own boundary
                        self.assertEqual(ack[0]["pc"], RESUME[name])
        # synchronizer (2) + longest instruction + ACK + redirect
        self.assertEqual(worst, 6)

    def test_all_256_vectors(self):
        for vector in range(256):
            dut = cpu(bootstrap([NOP]), requests=[(14, vector)])
            rows = dut.run(30)
            ack = next(r for r in rows if r["ack"])
            self.assertEqual((ack["bus_owner"], ack["bus"]), ("irqc", vector))
            redirect, fetch = rows[ack["cycle"]], rows[ack["cycle"] + 1]
            self.assertEqual(redirect["pc"], ack["pc"])
            self.assertIn(ack["pc"], redirect["stack"])
            self.assertIsNone(redirect["bus_owner"])
            self.assertEqual((fetch["pc"], fetch["consume"]), (0x700 | vector, 1))

    def test_wai_waits_then_resumes_after_it(self):
        dut = cpu(bootstrap([WAI, NOP]), requests=[(40, 0x01)])
        rows = dut.run(50)
        ack = next(r for r in rows if r["ack"])
        self.assertEqual((ack["pc"], ack["cycle"]), (0x101, 43))
        self.assertEqual(handler_fetch_edge(rows) - 40, 4)

    def test_pulse_withdrawn_while_masked_is_lost(self):
        dut = cpu(bootstrap([NOP]), irq=lambda n: n == 2)
        self.assertEqual(sum(r["ack"] for r in dut.run(60)), 0)

    def test_level_spanning_rei_and_second_service(self):
        # IRQ held from reset: taken at the first REI, and again at each
        # handler REI until it is withdrawn.
        chunks = bootstrap([NOP])
        chunks[0x730] = [REI]
        dut = cpu(chunks, irq=lambda n: n < 15, vectors=[0x30] * 4)
        rows = dut.run(60)
        self.assertEqual(sum(r["ack"] for r in rows), 2)
        self.assertEqual([r["pc"] for r in rows if r["ack"]], [0x024, 0x024])
        self.assertEqual(dut.ie, 1)


class Return(unittest.TestCase):
    def test_cmp_branch_decision_survives_handler(self):
        # CMP A,R0 (equal) then JZ; the handler clears Z via LDA #1, then REI.
        chunks = bootstrap(ldi(0, 1) + [alu(5, 1)] + branch(1, 0x180))
        chunks[0x700] = ldi(0, 2) + [REI]
        probe = cpu(chunks)
        cmp_cycle = next(r["cycle"] for r in probe.run(30) if r["byte"] == alu(5, 1))
        dut = cpu(chunks, requests=[(cmp_cycle - 2, 0x00)])
        rows = dut.run(cmp_cycle + 20)
        ack = next(r for r in rows if r["ack"])
        self.assertEqual((ack["cycle"], ack["pc"]), (cmp_cycle + 1, 0x103))
        self.assertIn(0x180, [r["pc"] for r in rows])

    def test_rei_return_is_three_cycles_then_resume_or_reenter(self):
        for level_until, expected in ((0, "resume"), (999, "reenter")):
            chunks = bootstrap([NOP])
            chunks[0x700] = [REI]
            dut = cpu(chunks, requests=[(14, 0x00)],
                      irq=lambda n: 14 <= n < level_until, vectors=[0x00] * 9)
            rows = dut.run(40)
            start = next(i for i, r in enumerate(rows) if r["pc"] == 0x700)
            after = rows[start + 3]
            self.assertLessEqual(after["cycle"] - rows[start]["cycle"], 4)
            if expected == "resume":
                self.assertEqual((after["consume"], after["ack"]), (1, 0))
            else:
                self.assertEqual((after["consume"], after["ack"]), (0, 1))

    def test_handler_returning_with_ret_stays_masked(self):
        chunks = bootstrap([NOP])
        chunks[0x700] = [RET]
        dut = cpu(chunks, requests=[(14, 0x00)], irq=lambda n: n > 20)
        rows = dut.run(60)
        self.assertEqual((sum(r["ack"] for r in rows), dut.ie), (1, 0))


if __name__ == "__main__":
    unittest.main()

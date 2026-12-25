"""Assembler tests (DR-0001 and DR-0005 verification).

Expected opcode bytes and cycle counts are written out here from the DR-0001
tables.  Nothing expected is computed by, or read from, the assembler.
"""
import contextlib
import io
import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from adderless_asm import AsmError, assemble, main  # noqa: E402

NOT_TAKEN_TAKEN = "2 not taken / 3 taken"

# MOV dst,src: rows are dst, columns are src, both in the order below.
REGS = ["A", "R0", "R1", "R2", "R3", "R4", "R5", "R6"]
MOV_TABLE = """
    00 01 02 03 04 05 06 07
    08 09 0A 0B 0C 0D 0E 0F
    10 11 12 13 14 15 16 17
    18 19 1A 1B 1C 1D 1E 1F
    20 21 22 23 24 25 26 27
    28 29 2A 2B 2C 2D 2E 2F
    30 31 32 33 34 35 36 37
    38 39 3A 3B 3C 3D 3E 3F
"""

# Class 01, one row per mnemonic, registers A, R0..R6.
REGISTER_OPS = [
    ("INC {}", "40 41 42 43 44 45 46 47"),
    ("DEC {}", "48 49 4A 4B 4C 4D 4E 4F"),
    ("AND A,{}", "50 51 52 53 54 55 56 57"),
    ("OR A,{}", "58 59 5A 5B 5C 5D 5E 5F"),
    ("XOR A,{}", "60 61 62 63 64 65 66 67"),
    ("CMP A,{}", "68 69 6A 6B 6C 6D 6E 6F"),
]

# Every other defined opcode: (source, expected bytes, cycle column).
OTHERS = [
    ("SHL", "70", "1"),
    ("SHR", "78", "1"),
    *[(f"JMP 0x{a}5A", f"{b} 5A", "2") for a, b in zip(
        range(8), "80 81 82 83 84 85 86 87".split())],
    *[(f"JZ 0x{a}5A", f"{b} 5A", NOT_TAKEN_TAKEN) for a, b in zip(
        range(8), "88 89 8A 8B 8C 8D 8E 8F".split())],
    *[(f"JNZ 0x{a}5A", f"{b} 5A", NOT_TAKEN_TAKEN) for a, b in zip(
        range(8), "90 91 92 93 94 95 96 97".split())],
    *[(f"JC 0x{a}5A", f"{b} 5A", NOT_TAKEN_TAKEN) for a, b in zip(
        range(8), "98 99 9A 9B 9C 9D 9E 9F".split())],
    *[(f"JNC 0x{a}5A", f"{b} 5A", NOT_TAKEN_TAKEN) for a, b in zip(
        range(8), "A0 A1 A2 A3 A4 A5 A6 A7".split())],
    ("LDA A,#0x12", "C0 12", "2"),
    ("MOV A,#0x12", "C0 12", "2"),
    ("MOV R0,#0x12", "C2 12", "2"),
    ("MOV R1,#0x12", "C4 12", "2"),
    ("MOV R2,#0x12", "C6 12", "2"),
    ("MOV R3,#0x12", "C8 12", "2"),
    ("MOV R4,#0x12", "CA 12", "2"),
    ("MOV R5,#0x12", "CC 12", "2"),
    ("MOV R6,#0x12", "CE 12", "2"),
    *[(f"OUT #{p}", b, "2") for p, b in enumerate(
        "D0 D1 D2 D3 D4 D5 D6 D7".split())],
    *[(f"IN #{p}", b, "2") for p, b in enumerate(
        "D8 D9 DA DB DC DD DE DF".split())],
    ("RET", "E0", "2"),
    ("REI", "E1", "3"),
    ("WAI", "E2", "1+wait+entry"),
    ("NOP", "E3", "1"),
    ("CLC", "E4", "1"),
    ("STC", "E5", "1"),
    *[(f"CALL 0x{a}5A", f"{b} 5A", "3") for a, b in zip(
        range(8), "F0 F1 F2 F3 F4 F5 F6 F7".split())],
]

# The 50 reserved opcode bytes, written out.
RESERVED = bytes.fromhex(
    "A8 A9 AA AB AC AD AE AF B0 B1 B2 B3 B4 B5 B6 B7"
    "B8 B9 BA BB BC BD BE BF"
    "C1 C3 C5 C7 C9 CB CD CF"
    "E6 E7 E8 E9 EA EB EC ED EE EF"
    "F8 F9 FA FB FC FD FE FF")

# SHL and SHR ignore the register field, so these bytes execute but the
# assembler always emits 70 and 78 (DR-0001).
NEVER_EMITTED_ALIASES = bytes.fromhex(
    "71 72 73 74 75 76 77 79 7A 7B 7C 7D 7E 7F")


def table():
    """Every (source, expected bytes, cycle column) case."""
    cases = []
    mov = MOV_TABLE.split()
    for d, dst in enumerate(REGS):
        for s, src in enumerate(REGS):
            cases.append((f"MOV {dst},{src}", mov[8 * d + s], "1"))
    for form, row in REGISTER_OPS:
        cases += [(form.format(r), b, "1") for r, b in zip(REGS, row.split())]
    return cases + OTHERS


def image_of(*chunks):
    """A NOP-filled image with (address, hex bytes) chunks placed."""
    image = bytearray(b"\xE3" * 2048)
    for address, text in chunks:
        for offset, byte in enumerate(bytes.fromhex(text)):
            image[(address + offset) % 2048] = byte
    return bytes(image)


class Opcodes(unittest.TestCase):
    def test_every_case(self):
        for source, expected, cycles in table():
            with self.subTest(source=source):
                statement = assemble(source).statements[0]
                self.assertEqual(statement.data, bytes.fromhex(expected))
                self.assertEqual(statement.cycles, cycles)

    def test_table_covers_every_canonical_opcode_and_no_reserved_one(self):
        opcodes = {bytes.fromhex(expected)[0] for _, expected, _ in table()}
        self.assertEqual(len(RESERVED), 50)
        self.assertEqual(
            opcodes,
            set(range(256)) - set(RESERVED) - set(NEVER_EMITTED_ALIASES))

    def test_table_covers_every_mnemonic(self):
        self.assertEqual(
            {source.split()[0] for source, _, _ in table()},
            set("MOV LDA INC DEC AND OR XOR CMP SHL SHR JMP JZ JNZ JC JNC "
                "OUT IN RET REI WAI NOP CLC STC CALL".split()))

    def test_case_is_ignored_for_mnemonics_and_registers(self):
        self.assertEqual(assemble("mov r0,a\nxor a,r6").image[:2],
                         bytes([0x08, 0x67]))

    def test_mask_bytes(self):
        program = assemble(
            "MOV R0,#0x0F\nAND A,R0\nOR A,R0\nXOR A,R0\n")
        self.assertEqual(program.image,
                         image_of((0, "C2 0F 51 59 61")))

    def test_reserved_values_are_ordinary_operand_bytes(self):
        program = assemble(
            "MOV R0,#0xF8\nLDA A,#0xE6\nJMP 0x0C1\nCALL 0x7FF\n")
        self.assertEqual(program.image,
                         image_of((0, "C2 F8 C0 E6 80 C1 F7 FF")))


class Layout(unittest.TestCase):
    def test_empty_source_is_all_nop(self):
        self.assertEqual(assemble("; nothing\n").image, b"\xE3" * 2048)

    def test_labels_forward_backward_and_org(self):
        program = assemble(
            "start: JZ later\n"
            " .org 0x345\n"
            "later:\n"
            "  also: JMP start\n"
            "  CALL also ; comment\n")
        self.assertEqual(program.image, image_of(
            (0, "8B 45"), (0x345, "80 00 F3 45")))
        self.assertEqual(program.labels,
                         {"start": 0, "later": 0x345, "also": 0x345})

    def test_number_forms(self):
        program = assemble("MOV A,#255\nMOV A,#0b101\nMOV A,#0X0a\n")
        self.assertEqual(program.image,
                         image_of((0, "C0 FF C0 05 C0 0A")))

    def test_location_wraps(self):
        program = assemble(".org 0x7FF\nINC A\nafter: DEC A\n")
        self.assertEqual(program.image, image_of((0x7FF, "40 48")))
        self.assertEqual(program.labels["after"], 0)


class Dr0005Images(unittest.TestCase):
    def check(self, source, *chunks):
        self.assertEqual(assemble(source).image, image_of(*chunks))

    def test_taken_jz(self):
        self.check("LDA A,#0\nJMP 0x010\n.org 0x010\nJZ 0x345\n"
                   ".org 0x345\nNOP\n",
                   (0, "C0 00 80 10"), (0x010, "8B 45"))

    def test_wrapping_call(self):
        program = assemble(
            "NOP\nLDA A,#0\nJMP 0x7FF\n"
            ".org 0x3E3\nRET\n"
            ".org 0x7FF\nCALL 0x3E3\n")
        self.assertEqual(program.image, image_of(
            (0, "E3 C0 00 87 FF"), (0x3E3, "E0"), (0x7FF, "F3")))
        self.assertEqual(program.image[0], 0xE3)
        self.assertEqual(program.shared, {0: [1, 7]})
        self.assertIn("; 0x000 is shared by lines 1, 7", program.listing())
        self.assertIn("0x7FF  F3 E3", program.listing())

    def test_rei(self):
        self.check("CALL 0x010\nNOP\n.org 0x010\nREI\n",
                   (0, "F0 10 E3"), (0x010, "E1"))

    def test_back_to_back_ports(self):
        self.check("LDA A,#0xA5\nOUT #3\nIN #5\nNOP\n",
                   (0, "C0 A5 D3 DD E3"))


class Errors(unittest.TestCase):
    def run_main(self, source):
        """Return (exit code, stderr, image written?, listing written?)."""
        with tempfile.TemporaryDirectory() as directory:
            path, image, listing = (os.path.join(directory, n)
                                    for n in ("p.s", "p.bin", "p.lst"))
            with open(path, "w", encoding="utf-8") as handle:
                handle.write(source)
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = main([path, "-o", image, "-l", listing])
            return (code, stderr.getvalue(),
                    os.path.exists(image), os.path.exists(listing))

    def reject(self, source, line, needle):
        with self.subTest(source=source):
            code, stderr, image, listing = self.run_main(source)
            self.assertEqual(code, 1)
            self.assertIn(f"p.s:{line}: ", stderr)
            self.assertIn(needle, stderr)
            self.assertFalse(image)
            self.assertFalse(listing)

    def test_success_writes_both(self):
        self.assertEqual(self.run_main("NOP\n"), (0, "", True, True))

    def test_add_and_subtract(self):
        for word in ("ADD", "SUB", "ADC", "SBC", "add", "ADDI", "SUI"):
            self.reject(f"NOP\n{word} A,R0\n", 2, "no adder")

    def test_negative_controls(self):
        for source, needle in (
                ("FOO", "unknown mnemonic"),
                (".byte 0xF8", "unknown mnemonic or directive"),
                ("\u0131N #1", "unknown mnemonic"),
                ("JMP 0x800", "out of range"),
                ("CALL 2048", "out of range"),
                (".org 0x800", "out of range"),
                ("OUT #8", "out of range"),
                ("IN #8", "out of range"),
                ("INC R7", "not a register"),
                ("MOV R7,A", "not a register"),
                ("MOV A,R7", "not a register"),
                ("MOV R7,#1", "not a register"),
                ("LDA A,#0x100", "out of range"),
                ("MOV R0,#256", "out of range"),
                ("MOV R0,#" + "9" * 5000, "out of range"),
                ("MOV R0,#-1", "bad immediate"),
                ("MOV R0,#1+1", "bad immediate"),
                ("MOV R0,#010", "bad immediate"),
                ("MOV R0,5", "not a register"),
                ("JMP start+1", "bad target address"),
                ("JMP nowhere", "undefined label"),
                ("OUT 3", "written with '#'"),
                ("LDA R0,#1", "LDA is written"),
                ("LDA A,R0", "LDA is written"),
                ("AND R0,R1", "AND is written"),
                ("SHL A", "takes 0 operand"),
                ("INC", "takes 1 operand"),
                ("MOV A", "takes 2 operand"),
                ("A: NOP", "reserved"),
                ("nop: NOP", "reserved")):
            self.reject(source + "\n", 1, needle)
        self.reject("x: NOP\nx: NOP\n", 2, "already defined on line 1")
        self.reject("x:\n.org 4\nNOP\n", 2, "followed by .org")

    def test_overlap(self):
        self.reject("INC A\n.org 0\nDEC A\n", 3,
                    "overlap at 0x000: 0x48 here, 0x40 from line 1")
        self.reject("JMP 0x123\n.org 1\nNOP\n", 3, "overlap at 0x001")

    def test_overlap_through_the_wrap(self):
        # The wrapped operand (0xE4) meets a different byte at 0x000, in
        # either source order.
        self.reject("NOP\n.org 0x7FF\nCALL 0x3E4\n", 3, "overlap at 0x000")
        self.reject(".org 0x7FF\nCALL 0x3E4\n.org 0\nNOP\n", 4,
                    "overlap at 0x000")

    def test_every_error_is_reported(self):
        with self.assertRaises(AsmError) as caught:
            assemble("JMP nowhere\nADD\nOUT #9\n", "p.s")
        self.assertEqual([e.split(":")[1] for e in caught.exception.errors],
                         ["1", "2", "3"])


if __name__ == "__main__":
    unittest.main()

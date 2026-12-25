#!/usr/bin/env python3
"""Assembler for the adderless CPU instruction set (DR-0001).

    python3 asm/adderless_asm.py prog.s -o prog.bin [-l prog.lst]

Writes a 2,048-byte ROM image and, on request, a listing with cycle counts.
On any error it writes neither.  Standard library only.  See asm/README.md
for the source syntax.
"""
import argparse
import re
import sys

ROM_BYTES = 2048
ADDR_MASK = ROM_BYTES - 1
NOP = 0xE3

# Register field, DR-0001 "Registers named by the ISA".
REGISTERS = {name: field for field, name in enumerate(
    ("A", "R0", "R1", "R2", "R3", "R4", "R5", "R6"))}

# mnemonic -> (opcode byte, cycle count), no operands.
# SHL and SHR ignore rrr in hardware; DR-0001 has the assembler emit 000.
IMPLIED = {
    "SHL": (0x70, "1"), "SHR": (0x78, "1"),
    "RET": (0xE0, "2"), "REI": (0xE1, "3"), "WAI": (0xE2, "1+wait+entry"),
    "NOP": (NOP, "1"), "CLC": (0xE4, "1"), "STC": (0xE5, "1"),
}
UNARY = {"INC": 0x40, "DEC": 0x48}                            # op r
ACCUMULATOR = {"AND": 0x50, "OR": 0x58, "XOR": 0x60, "CMP": 0x68}  # op A,r
# mnemonic -> (opcode byte with aaa = 000, cycle count), one 11-bit target.
CONDITIONAL = "2 not taken / 3 taken"
TARGETED = {
    "JMP": (0x80, "2"), "JZ": (0x88, CONDITIONAL), "JNZ": (0x90, CONDITIONAL),
    "JC": (0x98, CONDITIONAL), "JNC": (0xA0, CONDITIONAL),
    "CALL": (0xF0, "3"),
}
PORTED = {"OUT": (0xD0, "2"), "IN": (0xD8, "2")}              # op #p
MOVES = ("MOV", "LDA")

MNEMONICS = frozenset(IMPLIED) | frozenset(UNARY) | frozenset(ACCUMULATOR) \
    | frozenset(TARGETED) | frozenset(PORTED) | frozenset(MOVES)

# Spellings of add and subtract get a message naming the rule.  Any other
# unknown mnemonic fails too; this list only chooses the wording.
ARITHMETIC = frozenset(
    "ADD ADC ADDC ADI ACI ADDI ADCI SUB SBC SUBC SUBB SBB SUI SBI SUBI SBCI "
    "RSB NEG".split())

_LABEL = re.compile(r"([A-Za-z_][A-Za-z0-9_]*)\s*:\s*")
_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*\Z")
_NUMBER = re.compile(r"(0[xX][0-9A-Fa-f]+|0[bB][01]+|0|[1-9][0-9]*)\Z")


class AsmError(Exception):
    """One or more errors, each a ``file:line: message`` string."""

    def __init__(self, errors):
        super().__init__("\n".join(errors))
        self.errors = errors


class _Bad(Exception):
    """An error in the statement being processed."""


class Statement:
    """One source line and, after assembly, what it put in the image."""

    def __init__(self, line, text):
        self.line = line
        self.text = text
        self.address = None       # set for labels, .org and instructions
        self.mnemonic = None
        self.operands = []
        self.data = b""
        self.cycles = ""


class Program:
    def __init__(self, image, statements, labels, shared):
        self.image = image            # bytes, ROM_BYTES long
        self.statements = statements  # one per source line
        self.labels = labels          # name -> address
        self.shared = shared          # address -> source lines writing it

    def listing(self):
        rows = [f"{'LINE':>5}  {'ADDR':<5}  {'BYTES':<5}  "
                f"{'CYCLES':<21}  SOURCE"]
        for s in self.statements:
            address = "" if s.address is None else f"0x{s.address:03X}"
            data = " ".join(f"{b:02X}" for b in s.data)
            rows.append(f"{s.line:>5}  {address:<5}  {data:<5}  "
                        f"{s.cycles:<21}  {s.text}".rstrip())
        for address, lines in sorted(self.shared.items()):
            rows.append(f"; 0x{address:03X} is shared by lines "
                        f"{', '.join(map(str, lines))}")
        return "\n".join(rows) + "\n"


def _number(text, limit, what):
    if not _NUMBER.match(text):
        raise _Bad(f"bad {what} '{text}': expected a decimal, 0x or 0b number")
    base = {"0x": 16, "0b": 2}.get(text[:2].lower(), 10)
    digits = text if base == 10 else text[2:]
    digits = digits.lstrip("0") or "0"
    # The length test keeps int() away from absurdly long decimal strings.
    value = int(digits, base) if len(digits) <= 32 else limit + 1
    if value > limit:
        raise _Bad(f"{what} {text} is out of range 0..{limit} (0x{limit:X})")
    return value


def _hash(text, limit, what):
    if not text.startswith("#"):
        raise _Bad(f"{what} is written with '#', got '{text}'")
    return _number(text[1:].strip(), limit, what)


def _register(text):
    field = REGISTERS.get(text.upper())
    if field is None:
        raise _Bad(f"'{text}' is not a register (A or R0 to R6)")
    return field


def _target(text, labels):
    if _NAME.match(text):
        if text not in labels:
            raise _Bad(f"undefined label '{text}'")
        return labels[text]
    return _number(text, ADDR_MASK, "target address")


def _count(mnemonic, operands, wanted):
    if len(operands) != wanted:
        raise _Bad(f"{mnemonic} takes {wanted} operand(s), "
                   f"got {len(operands)}")


def _size(mnemonic, operands):
    """Bytes the statement occupies; needed before labels are known."""
    if mnemonic in TARGETED:
        return 2
    if mnemonic in MOVES and len(operands) == 2 and operands[1][:1] == "#":
        return 2
    return 1


def _encode(mnemonic, operands, labels):
    """Return (bytes, cycle count) for one instruction."""
    if mnemonic in IMPLIED:
        _count(mnemonic, operands, 0)
        opcode, cycles = IMPLIED[mnemonic]
        return bytes([opcode]), cycles
    if mnemonic in UNARY:
        _count(mnemonic, operands, 1)
        return bytes([UNARY[mnemonic] | _register(operands[0])]), "1"
    if mnemonic in ACCUMULATOR:
        _count(mnemonic, operands, 2)
        if operands[0].upper() != "A":
            raise _Bad(f"{mnemonic} is written '{mnemonic} A,r'")
        return bytes([ACCUMULATOR[mnemonic] | _register(operands[1])]), "1"
    if mnemonic in TARGETED:
        _count(mnemonic, operands, 1)
        opcode, cycles = TARGETED[mnemonic]
        target = _target(operands[0], labels)
        return bytes([opcode | target >> 8, target & 0xFF]), cycles
    if mnemonic in PORTED:
        _count(mnemonic, operands, 1)
        opcode, cycles = PORTED[mnemonic]
        return bytes([opcode | _hash(operands[0], 7, "port")]), cycles
    _count(mnemonic, operands, 2)
    destination = _register(operands[0])
    source = operands[1]
    if mnemonic == "LDA" and (destination != 0 or not source.startswith("#")):
        raise _Bad("LDA is written 'LDA A,#imm8'; use MOV for other moves")
    if source.startswith("#"):
        value = _hash(source, 0xFF, "immediate")
        return bytes([0xC0 | destination << 1, value]), "2"
    return bytes([destination << 3 | _register(source)]), "1"


def assemble(source, name="<source>"):
    """Assemble source text into a Program, or raise AsmError."""
    errors = []   # (line, message)
    statements = []
    labels = {}
    defined_at = {}
    location = 0
    pending = []  # labels not yet followed by an instruction

    # Pass 1: parse, give every statement an address, collect labels.
    lines = source.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    for number, text in enumerate(lines, 1):
        statement = Statement(number, text.rstrip())
        statements.append(statement)
        code = text.split(";", 1)[0].strip()
        try:
            while match := _LABEL.match(code):
                label, code = match.group(1), code[match.end():]
                if label.upper() in MNEMONICS or label.upper() in REGISTERS:
                    raise _Bad(f"'{label}' is reserved and cannot be a label")
                if label in labels:
                    raise _Bad(f"label '{label}' is already defined on line "
                               f"{defined_at[label]}")
                labels[label] = statement.address = location
                defined_at[label] = number
                pending.append(label)
            if not code:
                continue
            word, *rest = code.split(None, 1)
            operands = ([o.strip() for o in rest[0].split(",")]
                        if rest else [])
            if word.lower() == ".org":
                if pending:
                    raise _Bad(f"label '{pending[0]}' is followed by .org; "
                               "put it after the .org")
                _count(".org", operands, 1)
                location = _number(operands[0], ADDR_MASK, "origin address")
                statement.address = location
                continue
            mnemonic = word.upper()
            # str.upper() folds some non-ASCII letters onto ASCII ones.
            if not word.isascii() or mnemonic not in MNEMONICS:
                if mnemonic in ARITHMETIC:
                    raise _Bad(f"'{word}' is rejected: this CPU has no adder "
                               "and no add or subtract instruction (DR-0001)")
                raise _Bad(f"unknown mnemonic or directive '{word}'")
            pending.clear()
            statement.address = location
            statement.mnemonic = mnemonic
            statement.operands = operands
            # Sequential addresses wrap modulo 2,048 (DR-0001).
            location = (location + _size(mnemonic, operands)) & ADDR_MASK
        except _Bad as bad:
            errors.append((number, str(bad)))
            pending.clear()

    # Pass 2: encode and place.  Two statements may write one address only
    # with the same value.
    placed = {}   # address -> (byte, line)
    shared = {}
    for statement in statements:
        if statement.mnemonic is None:
            continue
        try:
            statement.data, statement.cycles = _encode(
                statement.mnemonic, statement.operands, labels)
        except _Bad as bad:
            errors.append((statement.line, str(bad)))
            continue
        for offset, byte in enumerate(statement.data):
            address = (statement.address + offset) & ADDR_MASK
            if address not in placed:
                placed[address] = (byte, statement.line)
                continue
            other, line = placed[address]
            if byte != other:
                errors.append((
                    statement.line,
                    f"overlap at 0x{address:03X}: 0x{byte:02X} here, "
                    f"0x{other:02X} from line {line}"))
            else:
                shared.setdefault(address, [line]).append(statement.line)

    if errors:
        raise AsmError([f"{name}:{line}: {message}"
                        for line, message in sorted(errors,
                                                    key=lambda e: e[0])])
    image = bytearray([NOP]) * ROM_BYTES
    for address, (byte, _) in placed.items():
        image[address] = byte
    return Program(bytes(image), statements, labels, shared)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("source", help="assembly source file")
    parser.add_argument("-o", "--output", required=True,
                        help="2,048-byte ROM image to write")
    parser.add_argument("-l", "--listing", help="listing file to write")
    args = parser.parse_args(argv)
    try:
        with open(args.source, encoding="utf-8") as handle:
            program = assemble(handle.read(), args.source)
        if args.listing:
            with open(args.listing, "w", encoding="utf-8") as handle:
                handle.write(program.listing())
        with open(args.output, "wb") as handle:
            handle.write(program.image)
    except AsmError as error:
        print(error, file=sys.stderr)
        return 1
    except (OSError, UnicodeError) as error:
        print(f"{args.source}: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())

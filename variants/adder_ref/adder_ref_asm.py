"""Assembler of the adder-ref variant (DR-0006, issue #87).

The product assembler (asm/adderless_asm.py) with exactly one ISA feature
added: `ADD A,r` for r in R0..R6 encodes to `0x70 | rrr`, the SHL-slot
aliases DR-0006 gives the baseline.  `SHL` keeps only its canonical
`0x70`; `ADD A,A` does not exist (`0x70` is SHL); `SUB`, every other
add or subtract spelling and every reserved encoding are still errors.

Nothing is copied: the product module is loaded by path and its encode
step is wrapped, so both assemblers share one source revision of
everything that is not the ADD encoding.  Standard library only.

    python3 variants/adder_ref/adder_ref_asm.py prog.s -o prog.bin
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]

_spec = importlib.util.spec_from_file_location(
    "adderless_asm_base", REPO / "asm" / "adderless_asm.py")
base = importlib.util.module_from_spec(_spec)
sys.modules["adderless_asm_base"] = base
_spec.loader.exec_module(base)

ADD = 0x70                       # the SHL slot; rrr names the addend

base.ACCUMULATOR = {**base.ACCUMULATOR, "ADD": ADD}
base.MNEMONICS = base.MNEMONICS | {"ADD"}
base.ARITHMETIC = base.ARITHMETIC - {"ADD"}

_encode_product = base._encode


def _encode(mnemonic, operands, labels):
    if mnemonic != "ADD":
        return _encode_product(mnemonic, operands, labels)
    base._count("ADD", operands, 2)
    if operands[0].upper() != "A":
        raise base._Bad("ADD is written 'ADD A,r'")
    if operands[1].upper() == "A":
        raise base._Bad("ADD A,A does not exist: 0x70 is SHL")
    return bytes([ADD | base._register(operands[1])]), "1"


base._encode = _encode

AsmError = base.AsmError
Program = base.Program
ROM_BYTES = base.ROM_BYTES
assemble = base.assemble


def main(argv=None):
    return base.main(argv)


if __name__ == "__main__":
    sys.exit(main())

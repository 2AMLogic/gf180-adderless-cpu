# variants

Builds of this CPU that are **not the product**, kept outside the product
entry points (`rtl/`, `asm/`, `sim/`, `verification/`) so that nothing can
take them for it.  Each directory is one variant: its RTL (derived from the
product's, never edited), its assembler and simulator, its tests and its
evidence.

| Variant | What it is | Why it exists |
| --- | --- | --- |
| [`adder_ref/`](adder_ref/README.md) | The DR-0006 baseline `adder-ref`: the product core with `ADD A,r` on the seven SHL-slot aliases, adder cells allowed | The with-adder comparison of target-table row 11 ([`measurements/`](../measurements/README.md)) |

The product's gates do not read this tree: `tools/check_rtl.py` scans
`rtl/*.v`, `make asm-tests` and `make sim-tests` run the product assembler
and simulator, and the structural no-adder check fails every netlist mapped
from here by design.  `make adder-ref-tests` is the variant's own gate.

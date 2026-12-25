# asm: assembler for the adderless CPU

Turns [DR-0001](../spec/decisions/0001-instruction-set.md) assembly text into
a ROM image ([DR-0005](../spec/decisions/0005-tooling.md)). Original to this
repo, standard-library Python.

```sh
python3 asm/adderless_asm.py prog.s -o prog.bin -l prog.lst
make asm-tests
```

The image is exactly 2,048 raw bytes, the form [`sim/run.py`](../sim/README.md)
loads. Unused bytes are NOP (`0xE3`). On any error the assembler prints
`file:line: message` for each one, exits non-zero and writes neither the image
nor the listing (files already at those paths are left as they were).

## Syntax

One statement per line. `;` starts a comment. Mnemonics and register names
ignore case; labels do not.

```
start:  LDA  A,#0x0F        ; a label may share its line with an instruction
        CALL send
        JMP  start
        .org 0x040          ; origin directive
send:   OUT  #3
        RET
```

| Form | Operands |
|---|---|
| `MOV r,r` | `r` is `A` or `R0` to `R6` |
| `MOV r,#imm8`, `LDA A,#imm8` | the same byte for `MOV A,#imm8` and `LDA A,#imm8` |
| `INC r`, `DEC r` | |
| `AND A,r`, `OR A,r`, `XOR A,r`, `CMP A,r` | the first operand is always `A` |
| `SHL`, `SHR` | none; the register field is emitted as `000` |
| `JMP t`, `JZ t`, `JNZ t`, `JC t`, `JNC t`, `CALL t` | `t` is a label or an address `0` to `0x7FF` |
| `OUT #p`, `IN #p` | port `0` to `7` |
| `RET`, `REI`, `WAI`, `NOP`, `CLC`, `STC` | none |
| `.org n` | address `0` to `0x7FF` |

Numbers are decimal (no leading zeros), `0x` hex or `0b` binary. There are no
expressions, macros, data directives or pseudo-instructions. A label cannot be
a mnemonic or register name, and cannot sit directly before `.org` (put it
after).

`ADD`, `SUB`, `ADC`, `SBC` and their other spellings are errors: the CPU has no
adder. There is no way to emit a reserved opcode. A reserved value is fine as an
immediate or address byte. Tests that need a reserved opcode patch the image
themselves.

## Wrap and overlap

Addresses advance modulo 2,048, so an instruction at `0x7FF` puts its second
byte at `0x000`, and assembly continues from there. To share a byte, write both
statements: they may land on one address **only if the two bytes are equal**.
Different bytes are an error, whether they meet through the wrap or through
`.org`.

The DR-0005 wrapping `CALL` image shares `0xE3` at `0x000` between the reset
`NOP` and the low byte of `CALL 0x3E3`:

```
        NOP                 ; 0x000: E3
        LDA  A,#0
        JMP  0x7FF
        .org 0x3E3
        RET
        .org 0x7FF
        CALL 0x3E3          ; F3 at 0x7FF, E3 at 0x000 again
```

The listing ends with a `shared by lines` note for every such address.

## Listing

Columns are line, address, bytes, cycles and source. Cycle counts are DR-0001's.
Conditional branches show `2 not taken / 3 taken`. `WAI` shows `1+wait+entry`,
because its count depends on how long it waits.

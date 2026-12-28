# No-adder check: cell functions and test circuits

Inputs for `tools/check_no_adder.py` (DR-0001, verification method step 3).
The method and its limits are in that file's docstring.

```
python3 -I tools/check_no_adder.py --netlist mapped.v \
    --elaborated elaborated.json --out inventory.json
make no-adder-tests       # hermetic: no PDK, Yosys or klt
make no-adder-netlists    # regenerate; needs yosys and a gf180mcu PDK
```

`elaborated.json` is `yosys -p 'read_verilog ...; hierarchy -top T; proc;
write_json elaborated.json'`.  `--mapped-only` skips that check and the
report says so.

| Path | Contents |
|---|---|
| `circuits/` | RTL test circuits |
| `netlists/` | mapped to `gf180mcu_fd_sc_mcu7t5v0`, `tt_025C_5v00`; command and tool versions in `PROVENANCE.json` |
| `elaborated/` | Yosys elaborated form of each circuit |
| `cells.json` | pin directions and logic functions only, from the liberty file |

## Cell functions: source and licence

`cells.json` is derived from
`gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib` as installed by ciel, version
`f6eeac7dad085ffcc829ccfd721f7b4ce39edcf7`; the file records its SHA-256.
The library is Copyright 2022 GlobalFoundries PDK Authors, licensed under
the Apache License 2.0 (the same text as this repository's `LICENSE`).
Changes: everything but pin directions, output functions and single-bit state
groups was removed. The checker treats flip-flops and latches as state
boundaries, checks latches a second time as transparent D-to-Q gates
(latches on more than one enable are reported as incomplete), and rejects
unsupported statetable, state-bank and three-state cells.  Regenerate with
`extract_cells.py LIBERTY SOURCE_NOTE`.

DR-0001 and DR-0006 cite upstream library `43beb45e4d32`; this copy is the
ciel build above and was not compared against that commit.

Since issue #81 the checker builds every cone in its own BDD and reports
a budget that runs out under `incomplete` (see SCALE in its docstring);
`flow/flow_cpu.py` runs it on the CPU and archives the compact inventory.

Since issue #84 a carry signature fails a netlist only when it is a
two-word carry (THE TWO-WORD RULE in the docstring): operands that are
bits of two data words, carry the same lower bit of both.  The words come
from the elaborated design, so `--elaborated` now feeds the mapped check
too.  `--control-word NAME` declares a whole control word and
`--control-word NAME[high:low]` declares an inclusive field.  The CPU
flow declares `state` and `ir[7:3]`.  For gate outputs with up to
24 sources, `carry_signatures` records a discovered exclusion with
`verdict: "excluded"` and its `reason`, alongside a qualifying carry at
the same gate if there is one.
For wider outputs the search tests only candidates the rule can accept.
The negative controls 6 to 9
(`carry_select`, `subtract_complement`, `shifted_adder`, `decoder_adder`)
have no adder cell and are rejected on a two-word carry of `a` and `b`
for every carry-dependent sum bit; `decode_parity` is the decoder that is
the same function as a sum bit and passes the carry test (its
parity-shaped cones are still reported as unclassified).

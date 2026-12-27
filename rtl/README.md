# rtl

Verilog sources.

| File | What it is |
| --- | --- |
| `adderless_cpu.v` | CPU top level: DR-0003's signals plus `clk` and `rst_n` (active low, asynchronous assert). Resolves the tri-state `data` bus. |
| `adderless_core.v` | The CPU core, from DR-0001 to DR-0004, with the data bus split into input, output and output-enable. No word-level `+`, `-`, `<` or `>`; `make check-rtl` enforces it. |
| `smoke_reg.v` | Toolchain exercise for the harness (issue #2); not part of the CPU. |

The core (`adderless_core`) is synthesized to `gf180mcu_fd_sc_mcu7t5v0` at
`tt_025C_5v00` with `addf`/`addh` excluded, and passes its directed suite
zero-delay on that mapped netlist (`make flow-cpu`, [flow/README.md](../flow/README.md)).
The structural no-adder check on the mapped core fails on opcode-decode
carry signatures and leaves the datapath cones unclassified, so #3 F2 is
not established. The timing estimates are pre-layout. It has not been
placed, routed or timed on extracted parasitics. The tri-state wrapper
(`adderless_cpu`) is not mapped; it is RTL in every simulation.

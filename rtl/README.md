# rtl

Verilog sources.

| File | What it is |
| --- | --- |
| `adderless_cpu.v` | CPU top level: DR-0003's signals plus `clk` and `rst_n` (active low, asynchronous assert). Resolves the tri-state `data` bus. |
| `adderless_core.v` | The CPU core, from DR-0001 to DR-0004, with the data bus split into input, output and output-enable. No word-level `+`, `-`, `<` or `>`; `make check-rtl` enforces it. |
| `smoke_reg.v` | Toolchain exercise for the harness (issue #2); not part of the CPU. |

The core (`adderless_core`) is synthesized to `gf180mcu_fd_sc_mcu7t5v0` at
`tt_025C_5v00` with `addf`/`addh` excluded, and passes its directed suite
and the agreement suite zero-delay on that mapped netlist, after its
hold repair (`make flow-cpu`, [flow/README.md](../flow/README.md)).
The structural no-adder check on the mapped core fails on opcode-decode
carry signatures and leaves the datapath cones unclassified, so #3 F2 is
not established. `strobe` and the cycle-2 `select` read the port as a
one-hot register latched with the opcode (`port_oh`), never as a decode
of `ir`: a decode of `ir` shares gates with the cycle-1 `prog_data`
decode, and synthesis rebuilds a `prog_data -> strobe` path whose
nominal budget is zero (DR-0006: ROM data and strobe both due at 3T/4).
The pre-layout timing estimates meet setup, hold and the DR-0003 OUT
release deadline at all five DR-0006 views after the flow buffers
`data_oe` and runs `repair_timing -hold`. These estimates use zero
wire delay. The core has not been placed, routed
or timed on extracted parasitics. The tri-state wrapper (`adderless_cpu`)
is not mapped; it is RTL in every simulation.

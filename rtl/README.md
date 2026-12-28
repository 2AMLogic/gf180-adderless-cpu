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
not established. The OUT strobe reads a one-hot port register
(`port_oh`) latched with the opcode. This keeps the live ROM decode
out of the strobe path, whose nominal decode budget is zero (DR-0006).
The IN select uses a clock-low latch to keep a single output driver
across the fetch-to-IN edge. The IN cycle presents the registered
port to the latch. A retiring-port mask permits continuous same-port
reads and clears a departing port before a different port can assert.

The pre-layout flow checks setup, hold, OUT release and IN select
continuity across five corners at both load/slew pairs. These checks
use zero wire delay. The tri-state wrapper (`adderless_cpu`) stays
in RTL for the functional suites. Placement, routing and extracted
timing are later steps.

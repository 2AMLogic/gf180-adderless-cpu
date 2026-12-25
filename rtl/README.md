# rtl

Verilog sources.

| File | What it is |
| --- | --- |
| `adderless_cpu.v` | CPU top level: DR-0003's signals plus `clk` and `rst_n` (active low, asynchronous assert). Resolves the tri-state `data` bus. |
| `adderless_core.v` | The CPU core, from DR-0001 to DR-0004, with the data bus split into input, output and output-enable. No word-level `+`, `-`, `<` or `>`; `make check-rtl` enforces it. |
| `smoke_reg.v` | Toolchain exercise for the harness (issue #2); not part of the CPU. |

The CPU has been simulated at zero delay only. It has not been synthesized
to the library, placed, routed or timed.

# Later `data_oe` trials: a separate chain for the pin (issue #107, not closed)

Follows [the physical flow notes](README.md#what-the-committed-evidence-says).
Two hand-run routes tried inverters between the enable flip-flop and the
pin, which `repair_design` does not remove. Neither is recorded evidence:
no DRC, LVS or `klt sta` pass was run on them, and the committed netlist,
route and records are unchanged. Both used `request-par.json` (seed 2,
70 %) on a changed input netlist. The first is the committed hold repair
with its `OE_BUFFERS` chain replaced by hand. The second is a scratch hold
repair with `inv_1 -> buf_20 -> buf_1 -> inv_20` to the pin, whose buffers
`repair_design` removes.
Readings are OpenROAD with the clock slew applied, on extracted SPEF.

| Trial | `data_oe` release, `ss_125C_4v50`, 50 fF / 1.0 ns (budget 4.5) | rest, in the views read |
| --- | ---: | --- |
| `inv_1` -> `inv_8` to the pin; the enable's internal loads stay on the flip-flop | 4.671 ns (**-0.171**) | setup at the five max-RC views and min-RC hold at the five corners, 10 fF, nonnegative; worst hold +0.027 |
| `inv_1` -> `inv_20` to the pin, `inv_1` -> `inv_8` to the internal loads | 4.810 ns (**-0.310**) | `_2049_/Q -> select[3]` setup **-0.882**; hold at `ff_n40C_5v50` and `ss_125C_4v50`, 10 fF, nonnegative |

Sizes are those in the input netlist; place-and-route may resize them. In
the first trial the routed path was clock latency to 2.413 ns, the
flip-flop (resized to `dffrnq_2`, driving 0.050 pF) 1.711 ns, then the two
inverters 0.546 ns.

The first trial's netlist is not one the hold step produces. Branch
`wip/issue-107-oe-chains` moves chains of this kind into the hold step:
its netlist estimates met setup, hold and release in a scratch run (mapped
simulation and select timing not run), but it
follows the second trial's topology and its committed records are not
regenerated.

## Splitting the enable flip-flop (later attempt, not closed)

The hold step was changed to copy the flip-flop behind `data_oe` (same
cell, `CLK`, `D`, `RN`). The copy drives the port alone and the original
keeps every internal load. The code is on `wip/issue-107-oe-split` (not for
merge). No RTL, spec or committed evidence changes. Readings below are
OpenROAD or `klt sta` on extracted SPEF, hand-run.

| Variant | Netlist estimates | Route |
| --- | --- | --- |
| **A**: split, no `OE_BUFFERS` chain (delete that loop on the branch); netlist `9d1791a2…` | no-adder, its control, mapped suites, their mutant controls and select timing passed. `sta-max` and `sta-min` **FAIL**: release late by up to 4.009 ns (`ss_125C_4v50`), because hold repair stacks delay cells on the pin; one other hold miss of 0.002 ns | only `data_oe` misses: release 4.997 ns (50 fF / 1.0 ns), hold -0.031 ns (`klt sta`). Path `data_oe_pin_ff` (`dffrnq_2`) -> `hold1` (`clkbuf_1`) -> pin |
| **B**: split, then the `OE_BUFFERS` chain on the pin net (the branch as pushed) | not run; netlist `7c4ea215…` | release 4.705 ns, hold met; **`select[3]` setup -0.846 ns** (`ss_125C_4v50`, 50 fF / 1.0 ns). `repair_design` left the chain's last `buf_20` on the pin |

### What-if on route A: resize one cell

Route A with `hold1` swapped from `clkbuf_1` to `buf_16` in OpenROAD
(`replace_cell`), keeping route A's SPEF:

| `data_oe` check | Worst reading | Margin |
| --- | ---: | ---: |
| max-RC falling release, `ss_125C_4v50`, 50 fF / 1.0 ns | 4.480 ns against 4.5 | +0.020 |
| min-RC hold, `ff_n40C_5v50`, 10 fF, no clock input slew | 1.505 ns arrival against 1.5 | +0.005 |
| min-RC hold, `ff_n40C_5v50`, 10 fF / 0.1 ns, clock slew applied | 1.523 ns arrival | +0.023 |

The other max-RC release readings are at or below these. This is **not** a
routed result: the swapped cell was not placed, rerouted or re-extracted,
and no DRC or LVS was run. The margins are small enough that re-extraction
could move either one past zero.

`klt place-and-route --eco` was tried for the same swap. From the route's
ODB it stopped with `DRT-0218`; from DEF plus guides the reroute sat at 93
violations and was stopped by hand
([klt issue](https://github.com/2AMLogic/klayout-tools/issues/12271)).

### What is left

1. A way to get the pin stage into the route. Either a working `--eco` step
   in `flow_physical.py`, or a netlist whose place-and-route leaves the
   right cell there.
2. Netlist estimates that pass on the split netlist. Route A's netlist does
   not, and variant B's were not run.
3. Regenerating every record from the hold step on.

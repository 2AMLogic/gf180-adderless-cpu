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

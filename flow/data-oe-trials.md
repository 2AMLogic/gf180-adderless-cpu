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

## Inverters behind the copy flip-flop (latest attempt, not closed)

The copy flip-flop now drives the pin through `clkbuf_1 -> buf_20 ->
inv_1 -> inv_16`. Without a clock tree, the two buffers hold the pin in the
netlist estimates. Place-and-route removed both and kept the inverters
(resized to `inv_3` and `inv_16` on the routes inspected), so no `--eco`
step and no RTL change is needed to get a pin stage into the route. The code
is on `wip/issue-107-oe-inverters` (not for merge).

**Netlist estimates** (`make flow-cpu-write` on that netlist, `9c6a704d…`;
the records it wrote are not committed): synthesis, hold repair, no-adder
and its control, mapped suites and their mutant controls, `sta-max` and
select timing passed. `sta-min` **FAIL**: `data_oe` hold -0.011 ns at
`ff_n40C_5v50` (the committed record fails too, -0.002 ns on
`prog_addr[9]`).

**Routes** of that netlist, `request-par.json` with only `seed` and the
input changed. Readings are from the extracted SPEF of each RC condition
(`klt sta` and the OpenROAD clock-slew pass):

| Seed | `data_oe` release, `ss_125C_4v50`, 50 fF / 1.0 ns (budget 4.5) | Rest |
| ---: | ---: | --- |
| 2 | 4.749 ns (**-0.249**) | every other min-RC and max-RC check passed |
| 3 | 4.549 ns (**-0.049**) | every other min-RC and max-RC check passed; worst hold is `data_oe`, +0.018 |
| 1, 4 | not read | routed; timing not run |

Seed 3 is the closest reading so far: the only miss is that one view's
release. It is not signoff evidence. Its `klt place-and-route` run wrote a
routed DEF, with 0 violations in the router log, but no JSON report. No DRC,
LVS or routed-netlist check was run on any of these routes. Seeds 1 and 4
were left unread because the host's disk filled and the OpenROAD container
image could no longer be pulled.

A what-if on the seed 2 route (`replace_cell`, same SPEF) put `inv_3 ->
inv_8` at 4.597 ns release against 4.749 as routed, with hold still met. A
netlist ending in `inv_8` makes the hold step add a delay cell to the pin,
and the estimates then miss release by more than 2 ns, so it was not routed.

### What is left

1. A route that passes every view: other seeds, or a smaller pin inverter.
   Seed 3 needs 0.049 ns at one view and has 0.018 ns of hold to spare.
2. The netlist `data_oe` hold estimate (-0.011 ns).
3. The equivalence proof (`make flow-equiv`, added since these trials
   began) on a netlist with a duplicated flip-flop. It was not run.
4. Regenerating every record from the hold step on.

## A pin stage without a copy, and the clock-tree buffer (adopted in part)

The sections above are kept as written; where they say the committed netlist
and route are unchanged, that was true when they were recorded. This attempt
changed both. The hold step now puts `clkbuf_1 -> buf_20 -> inv_1 -> inv_8`
between the enable flip-flop and the `data_oe` port, with the internal loads
left on the flip-flop, and the request sets `library.cts_buffer` to `buf_8`
(klt's default is `buf_4`) and `seed` 3. The recorded result is in
[the physical flow notes](README.md#what-the-committed-evidence-says): hold
closes and the OUT release still misses. The proof of equivalence passes on
this netlist. It could not be run on the copy-flip-flop netlist above:
`flow/flow_equiv.py` stops as BLOCKED because the repaired netlist's
sequential cells are not the synthesized ones.

Screening routes (hand-run, OpenROAD with the clock slew applied on extracted
SPEF, not signoff evidence; `clock` is `library.cts_buffer`). Release is at
`ss_125C_4v50`, 50 fF / 1.0 ns, budget 4.5 ns; hold is the `data_oe` or
worst slack at `ff_n40C_5v50`, 10 fF, the lower of the two slews.

| Pin path | clock | seed | other request change | release | hold |
| --- | --- | ---: | --- | ---: | ---: |
| committed netlist before this change | `buf_4` | 2 | none | 4.651 | +0.001 |
| same | `clkbuf_8` | 2 | none | 4.360 | **-0.121** |
| same | `clkbuf_16` | 2 | none | 4.277 | **-0.154** |
| copy flip-flop, `inv_1 -> inv_16` | `buf_8` | 3 | none | 4.017 | **-0.141** |
| no copy, `inv_1 -> inv_8` | `buf_8` | 2 | none | **4.705** | +0.026 |
| same (recorded) | `buf_8` | 3 | none | **4.602** | +0.039 |
| same | `buf_8` | 4 | none | **4.637** | +0.032 |
| same | `clkbuf_8` | 2 | none | **4.774** | +0.024 |
| same | `buf_8` | 3 | `max_fanout` 16 | 4.232 | **-0.086** |
| same | `buf_8` | 3 | `max_transition_ns` 1.5 | 4.418 | **-0.035**, and `select[3]` setup **-1.087** |
| no copy, `inv_1 -> inv_16` | `buf_8` | 2 | none | **5.037** | +0.022 |

`max_fanout` 16 is the lead not yet followed up: it meets the release with
0.27 ns to spare and needs 0.09 ns of hold on `data_oe`. Lowering the
request's `data_oe` `min_ns` did not change a pre-route hold estimate.

## A route that passes extracted timing (not yet adopted)

One hand-run route passes the extracted timing that
`flow/flow_physical.py` grades. It is **not** recorded evidence: the committed
netlist, request, route and records are unchanged, so
`evidence/cpu-sta-extracted.json` still reads FAIL.

It differs from the committed route in two ways:

- `floorplan.utilization_pct` is 65 instead of 70.
- In the hold-repaired netlist, `data_oe_stage3` is `clkinv_8` instead of
  `inv_1` and `data_oe_stage4` is `clkinv_20` instead of `inv_8`. No
  connection changes. The netlist is `e24fa808…`.

Branch `wip/issue-107-oe-resize` (not for merge) makes both changes. Its hold
step resizes the two cells after the last repair, and the netlist it wrote is
byte for byte the one routed here. Place-and-route kept both sizes.

Readings below are from that route, graded with `flow_physical.py`'s own
extraction, `klt sta` and clock-slew pass at all five views. Both the
minimum-RC and maximum-RC conditions returned PASS, including the ACK, vector
capture and IRQ second-stage paths.

| Load / input slew | `data_oe` release, maximum RC (budget 4.5 ns) | worst setup slack |
| --- | ---: | ---: |
| 10 fF / 0.1 ns | 4.319 ns | 0.000 |
| 10 fF / 1.0 ns | 4.436 ns | 0.000 |
| 50 fF / 0.1 ns | 4.360 ns | 0.000 |
| 50 fF / 1.0 ns | 4.477 ns | 0.000 |

The worst minimum-RC hold slack is +0.005 ns (`klt sta`, 10 fF) and +0.019 ns
with the clock slew applied. DRC is clean (0 violations) and LVS with power
connectivity matches. The placement core is 242.48 x 239.12 um, 0.057982 mm²:
over the 0.05 mm² target, within the 0.08 mm² fallback.

Not run on it: ERC, the missing-strap control, tap distance, the routed-netlist
checks, SDF simulation, `make flow-equiv`, and the pre-route netlist
estimates (`make flow-cpu`).

### Why the resize has to follow hold repair

With `clkinv_8 -> clkinv_20` given to the hold step from the start, repair
added one more delay cell next to the pin stage. That netlist routed with
release met and `data_oe` hold missed (-0.072 ns at 65 %, -0.076 ns at 66 %,
`klt sta`).

### Other routes screened

Release is at `ss_125C_4v50`, maximum RC, 50 fF / 1.0 ns. Hold is `data_oe`
at `ff_n40C_5v50`, minimum RC, `klt sta`. All use seed 3 and the committed
netlist unless stated.

| Change | release slack | hold slack |
| --- | ---: | ---: |
| none (reproduces the committed reading) | -0.102 | +0.021 |
| `max_fanout` 20 | +0.037 | -0.043 |
| `max_fanout` 24 | +0.210 | -0.090 |
| utilization 65 | +0.086 | -0.054 |
| utilization 75 | +0.237 | -0.101 |

These trade about 3 ns of release for 1 ns of hold, so none of those request
changes closed both. Swapping cell sizes in OpenROAD on a finished route's
SPEF (seconds per variant) suggested the larger inverter pair; the routed
result above then confirmed it.

## The resized route, adopted (issue #107)

The route above is now the committed one: `flow_cpu.py` resizes the two
cells after the last hold repair (`OE_RESIZE`), `request-par.json` uses
65 % utilization, and every dependent record was regenerated. It reproduces
the readings in the previous section. The statements there that nothing
committed changed, and which checks had not been run, describe the earlier
screening run; see [the current results](README.md#what-the-committed-evidence-says).

One correction: place-and-route does not keep both sizes. In the as-built
netlist `data_oe_stage3` is `clkinv_12` (upsized from `clkinv_8`) and
`data_oe_stage4` is `clkinv_20`.

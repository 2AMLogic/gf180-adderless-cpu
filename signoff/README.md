# signoff

The block manifest for the CPU and the tier report `klt signoff` grades from
it, with the `klt` pinned to commit `1d6a1014936f` in `layout/toolchain.json`.

**The report says `tier: null`, with 6 of 11 T1 items met. No tier is claimed.**
The spec is ratified; the manifest lists its eleven rows. A ratified row is a
target, not a result.

| File | What it is |
|---|---|
| `block-manifest.json` | What the block is, the spec rows and their status, and the evidence cited per item |
| `item{1,9,10}-inventory.json` | What each attestation checks |
| `envelopes/item{1,9,10}.json` | What `klt signoff --attest` wrote from the inventory |
| `tier-report.json` | The graded report |

```bash
make signoff-check signoff-tests   # the drift check and its failing cases
.venv-fv/bin/klt signoff --manifest signoff/block-manifest.json   # exit 3: below T1
```

## Met items, and what "met" covers

| Item | Covers | Does not cover |
|---|---|---|
| 1 Design sources | `rtl/adderless_core.v`, `rtl/adderless_cpu.v`, the synthesis request and the two netlists in `flow/netlists/` (as synthesized, and hold-repaired), by the digests `flow/evidence/cpu-synth.json` and `cpu-hold.json` recorded | Synthesis is not re-run. This item does not check equivalence of netlist and RTL; that is a separate [proof record](../flow/evidence/cpu-equiv.json) (`make flow-equiv`), with its own stale gate, `make equiv-current` |
| 3 DRC clean | Zero violations in the 84 rules the curated gf180mcu deck evaluated. See [DRC coverage](#drc-coverage) for the gaps | Full foundry DRC |
| 4 LVS clean | KLayout gate-level LVS matches the routed Verilog. The VDD/VSS pin-to-net check also matches across 3,714 instances | Transistor-level cell internals, IR drop and electromigration |
| 7 Post-layout verification | All 35 directed CPU tests pass with extracted max-RC SDF at 10 MHz. [Report](../verification/evidence/cpu-routed.json), [reproduction](../verification/README.md#routed-cpu-suite-digital-t1-item-7) | Other PVT views and extracted setup/hold, which [the flow record](../flow/evidence/cpu-sta-extracted.json) grades |
| 9 Testbenches shipped | The CPU benches in `item9-inventory.json`, the files they use, and each bench's `make` cold start | `make select-bench` needs the PDK and OpenROAD, `make flow-equiv` also needs Yosys, and `make adder-ref-rtl` the PDK cell models. The mapped-netlist suites run only inside `make flow-cpu` and `make compare`, whose runners exit 1 on recorded timing misses (`make` itself then returns 2), so no mapped run is a listed cold start. The cold starts ran at attestation; the check does not re-run them |
| 10 Repo hygiene | `LICENSE`, `README.md`, the target table, the verification and flow pages and the CI workflow, by raw bytes; the pin check and its failing cases | What the pages say |

Item 9 attests the benches listed and no others. Someone who adds a bench must
add it, with the files it uses, to the inventory; the check does not notice a
bench that was never listed.

## Routed core

The P&R record identifies the hold-repaired netlist it read and the GDS, DEF
and Verilog it produced. DRC, LVS and ERC all record the same GDS digest
(`88330de8…2a421aa0`). Both the baseline LVS and the missing-strap control
record the routed Verilog digest (`b4d7ce55…8ef9ed46`). The streams and
routed Verilog are build outputs. A fresh checkout can compare the recorded
digests and grade the reports. Re-hashing those outputs requires the build
artifacts. [P&R record](../flow/evidence/cpu-par.json)

LVS reports zero errors and five warnings. Three concern empty BJT, NFET and
PFET device classes. The other two cover pruning eight power-only cell types
from the signal comparison and anchoring 57 top-level pins by name.
[CPU LVS record](../flow/evidence/cpu-lvs.json)

### DRC coverage

The seven drawn layers without a deck rule are `0/0`, `21/10`, `34/10`,
`46/10`, `63/63`, `81/10` and `204/10`. The run skipped 75 rules. Item 3's
`coverage_disclosed` lists every skipped rule, all seven layers and the
20 deck-scope entries by name. The grader compares those three lists with
the CPU DRC report on every run. The report also lists 718 unmodeled rule
IDs. [Manifest](block-manifest.json) · [CPU DRC record](../flow/evidence/cpu-drc.json)

Two medium-voltage tap-distance rules, DF.13_MV and DF.14_MV, have
whole-polygon and voltage-selection approximations in the deck. A separate
every-point measurement on the same DEF placement bounds the maximum
distances at 8.89 µm for PMOS and 8.765 µm for NMOS against the 15 µm limit.
Removing all 409 tap cells makes the control fail.
[Tap-distance record](../flow/evidence/cpu-tap-distance.json)

## Unmet items

Items 5, 6 and 8 grade `no_evidence`. Items 2 and 11 cite the routed CPU
and have the specific grading reasons below.

| Item | Why it is unmet | Closes with |
|---|---|---|
| 2 Layout | `partial_coverage`. The route finished with zero unrouted nets and zero detailed-route violations. OpenROAD skipped `LEF58_EOLENCLOSURE` on Via1–Via4, so the P&R report is `ok_partial`. The repository stores the GDS digest only | A committed, reproducible routed stream and its item-2 attestation |
| 5 Corner verification vs a ratified spec | `cpu-sta-extracted.json` passes and the functional suite passes (`verification/evidence/cpu.json`), but the manifest cites no corner-verification evidence for this item yet | #114 |
| 6 Monte Carlo | No report, and no statement that no spec row is statistical | #114 |
| 8 Characterization report | No report | #115 |
| 11 Power delivery | `supply_spec_incomplete`. The ERC record retains the spec digest and the flow command, but drops the top-level `spec` path the grader uses to open the supply declaration. The P&R part also reports `ok_partial` | A gradeable ERC envelope naming the hashed spec and a passing P&R citation |

The power grid has Metal1 rails, Metal4/Metal5 straps and a named `filltie`
master. ERC reports one labelled island per supply and zero missing ties.
With the gf180mcu deck, `layers_in_stream_without_declaration` lists
`21/10`, `63/63` and `204/10`. The missing-strap control deletes five Metal4
VDD straps and retains all five VSS straps. Signal LVS still matches, while
power LVS detects `power.inconsistent_pin_net` on VDD. The manifest pins
this control as supporting evidence. Its GDS is the deliberately modified
copy. [ERC record](../flow/evidence/cpu-erc.json) ·
[Supply control](../flow/evidence/cpu-supply-control.json)

## The drift check

`check_signoff.py` runs in the CI `signoff` job with no PDK and no simulator.
It fails when:

- a cited or attested file changes;
- the report no longer follows from the manifest, or was edited by hand;
- the manifest disagrees with the target table's status or rows;
- a physical record differs from its `physical_record_sha256` file digest, or
  its GDS, placement DEF or LVS reference digest disagrees with the route;
- a credited physical item relies on a failed flow verdict or unchecked LVS supplies;
- a netlist digest in the item-1 inventory differs from the flow record;
- the item-7 simulation names a different routed DEF, netlist, extraction or directed bench;
- `klt` itself fails.

`test_check_signoff.py` exercises these failures on temporary copies. It
also grades the passing zero-delay mapped report as an item-7 citation.
That control must return `unmet / not_post_layout`. The routed citation
requires `require_sdf_delay_complete`, so dropping a cell delay fails the
signoff check.

The item-10 inventory binds hygiene files by raw bytes, so **any edit to
`README.md`, the CI workflow or another item-10 file turns the job red**
until item 10 is re-attested.

## Regenerating after a change

A red check means the record no longer describes the tree. Re-attesting is a
sign-off, not a way to turn CI green: make it a reviewed part of the change and
name the changed files in the pull request.

```bash
# For each item whose inventory or bound files changed.  Item 9 runs every
# cold start (PDK, OpenROAD, iverilog, uv); about four minutes on an 8-vCPU host.
.venv-fv/bin/klt signoff --attest 9 --inventory signoff/item9-inventory.json \
    -o signoff/envelopes/item9.json
git add signoff flow/netlists      # klt binds tracked files only
# In block-manifest.json, set evidence.<n>.content_hash to the envelope's
# provenance.input.content_hash.
.venv-fv/bin/klt signoff --manifest signoff/block-manifest.json \
    --format json -o signoff/tier-report.json   # exit 3 is expected below T1
```

For a new route, review the flow verdicts and the controls together. Take the
physical citations' `content_hash` values from the inputs the tools checked,
copy item 3's three disclosed lists from `cpu-drc.json`, and use `sha256sum`
on the six physical JSON files for `physical_record_sha256`. Re-run
`make cpu-routed-write` and include the SHA-256 of the new
`verification/evidence/cpu-routed.json` in that map. This binds the SDF
and test results as well as the HDL source set. Then regenerate the tier
report and run `make signoff-check signoff-tests`.

When the netlists change, copy them from `flow/build/` after `make flow-cpu`
(`synth-cpu/adderless_core_synth.v`, `cpu/hold/adderless_core_hold.v`) and take
the digests in `item1-inventory.json` from the flow records. Never copy a new
digest over an old netlist. Moving the `klt` pin also means updating
`pins.tools` in the item-9 inventory and regenerating all of the above.

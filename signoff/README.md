# signoff

The block manifest for the CPU and the tier report `klt signoff` grades from
it, with the `klt` pinned to commit `1d6a1014936f` in `layout/toolchain.json`.

**The report says `tier: null`, with 8 of 11 T1 items met
and item 6 not applicable. No tier is claimed.**
The spec is ratified; the manifest lists its eleven rows. A ratified row is a
target, not a result.

| File | What it is |
|---|---|
| `block-manifest.json` | What the block is, the spec rows and their status, and the evidence cited per item |
| `item{1,8,9,10}-inventory.json` | What each attestation checks |
| [`characterization.json`](characterization.json) | Measured results and outstanding checks for all 11 target rows, plus frequency, area and power for each 5 V view |
| `item6-statement.json` | Why no row of the target table is statistical |
| `envelopes/item{1,8,9,10}.json` | What `klt signoff --attest` wrote from the inventory |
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
| 5 Corner verification | Eight native `klt sta` reports of the routed DEF with extracted SPEF (min and max RC, 10/50 fF load, 0.1/1.0 ns slew, five 5 V views each, propagated 100 ns clock), and the 26 [DR-0005 agreement tests](../verification/evidence/corner/agreement.json) on the routed netlist. See [Corner verification](#corner-verification-item-5) | The agreement run is zero delay. No timing is simulated in it; item 7 runs the directed suite with max-RC SDF |
| 7 Post-layout verification | All 35 directed CPU tests pass with extracted max-RC SDF at 10 MHz. [Report](../verification/evidence/cpu-routed.json), [reproduction](../verification/README.md#routed-cpu-suite-digital-t1-item-7) | Other PVT views and extracted setup/hold, which [the flow record](../flow/evidence/cpu-sta-extracted.json) grades |
| 8 Characterization | Each ratified row has a verdict and cited records. All five DR-0006 views have routed frequency, area and power bindings. [CPU characterization](characterization.json) | Operation above the verified 10 MHz or power under a specific workload |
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

## Corner verification (item 5)

`flow/evidence/cpu-sta-extracted.json` removes the provenance from the STA
reports it nests, so those do not say which DEF they timed.
[`flow/corner_evidence.py`](../flow/corner_evidence.py) re-runs the same
requests on the reproduced route and keeps the native reports under
`verification/evidence/corner/`, with the native agreement report and its
request.

```bash
make flow-cpu           # PDK, Yosys, OpenROAD, iverilog
make flow-cpu-par       # make exits 2 on the recorded row-10 area miss
python3 flow/corner_evidence.py          # reproduce; add --write to publish
```

Run `flow-cpu-par` after `flow-cpu` even though `flow-cpu` exits non-zero on
its recorded pre-layout timing misses. The agreement run's delay model is
zero delay with the PDK functional cell models (`FUNCTIONAL`), no SDF, at a
100 ns clock.

Without `--write`, the run has to reproduce the committed reports. In both
modes the comparison leaves out the time the PDK was installed
(`provenance.pdk.install.synced`), which a reinstall of the same files
changes. The PDK revision and the install digest are still compared.

The grader checks each report's own status and slack, SPEF annotation and
routed geometry. It does not know which views are required, so
`check_signoff.py` adds:

- all eight RC, load and slew reports and the agreement run are cited;
- each STA request is DR-0006's (five corners, budgets, load, slew), by its
  digest, and the report names the DEF in `cpu-par.json` and the recorded
  SPEF;
- the flow's own `judge_sta` passes: setup, hold, OUT release and interface
  paths by RC condition, complete annotation and propagated clocks;
- the only unconstrained endpoint is the first-stage IRQ flip-flop
  (`_2065_/D`), the DR-0006 exception;
- the agreement run names the same netlist, all tests pass, and the bench,
  programs, traces, simulator and assembler are unchanged.

The clock-slew readings, OUT release among them, are OpenSTA's and are read
from `cpu-sta-extracted.json`, which the manifest pins.

## Item 6: not applicable

[`item6-statement.json`](item6-statement.json) accounts for rows 1 to 11 of
the target table. The manifest binds it and the table by SHA-256, so editing
either makes item 6 unmet until both are reviewed again. Row 9 carries
`reviewed_not_statistical`: the grader's text scan reads "first mismatch" as
a statistical term, and there it means a differing trace row. A ratified row
with a statistical limit needs `klt yield` evidence instead.

## Characterization (item 8)

The [report](characterization.json) gives a finding and evidence for each
spec row. Row 10 misses the 0.05 mm² area target. Rows 3, 5, 6 and 11 identify
the outstanding register-pattern, I/O, interrupt and routed-comparison checks.

The lowest routed Fmax estimate is 10.2731 MHz at `ss_125C_4v50`. Requesting
the ACK output path alongside the frequency gives the slack that reproduces
each corner's estimate. The select latch sets the aggregate worst setup
slack at the tested 100 ns period. Power uses engine-default switching
activity and the max-RC SPEF at that period.
[Five-view STA with paths](../verification/evidence/corner/sta-characterization.json)

After the physical flow above, reproduce that STA report with
`python3 flow/corner_evidence.py --characterization`. Add `--write` to
publish a reviewed run. When evidence changes, review the row verdicts,
figures and record digests in `characterization.json`, then regenerate its
field bindings with `python3 signoff/characterization.py --write-inventory`
and re-attest item 8 as described below.

## Unmet items

| Item | Why it is unmet | Closes with |
|---|---|---|
| 2 Layout | `partial_coverage`. The route finished with zero unrouted nets and zero detailed-route violations. OpenROAD skipped `LEF58_EOLENCLOSURE` on Via1–Via4, so the P&R report is `ok_partial`. The repository stores the GDS digest only | A committed, reproducible routed stream and its item-2 attestation |
| 11 Power delivery | `check_failed`. The one outstanding part is the P&R record, which reports `ok_partial` for the same skipped Via1–Via4 rules as item 2. The ERC and LVS parts are accepted: the same manifest with a P&R status of `ok` grades item 11 met, a control in `test_check_signoff.py` | P&R evidence the grader accepts ([#155](https://github.com/2AMLogic/gf180-adderless-cpu/issues/155)) |

The ERC record names its supply spec,
[`flow/request-erc-cpu.json`](../flow/request-erc-cpu.json), in `spec`. The
grader opens that file and compares it with the digest ERC recorded.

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
- the ERC record names no supply spec, or one that is missing, outside the
  repository or different from the file ERC read, even while item 11 is unmet;
- a credited physical item relies on a failed flow verdict or unchecked LVS supplies;
- a netlist digest in the item-1 inventory differs from the flow record;
- the item-7 simulation names a different routed DEF, netlist, extraction or directed bench;
- item 5's evidence is incomplete, fails or names another route (see above);
- item 8 omits a row, a cited record changes, or a corner figure or limiting
  path differs from the routed evidence;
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
sha256sum signoff/envelopes/item9.json
```

Item 8 cites the item 9 envelope for rows 2 and 4. If the envelope changed,
review those rows and set `records.bench_attestation.sha256` in
`signoff/characterization.json` to the digest above. Re-attest item 8 before
grading the manifest, even when both inventory files are unchanged.

```bash
python3 signoff/characterization.py --write-inventory
.venv-fv/bin/klt signoff --attest 8 --inventory signoff/item8-inventory.json \
    -o signoff/envelopes/item8.json
git add signoff flow/netlists      # klt binds tracked files only
# In block-manifest.json, set evidence.<n>.content_hash to the envelope's
# provenance.input.content_hash.
.venv-fv/bin/klt signoff --manifest signoff/block-manifest.json \
    --format json -o signoff/tier-report.json   # exit 3 is expected below T1
make signoff-check signoff-tests
```

For a new route, review the flow verdicts and the controls together. Take the
physical citations' `content_hash` values from the inputs the tools checked,
copy item 3's three disclosed lists from `cpu-drc.json`, and use `sha256sum`
on the six physical JSON files for `physical_record_sha256`. Re-run
`make cpu-routed-write` and include the SHA-256 of the new
`verification/evidence/cpu-routed.json` in that map. This binds the SDF
and test results as well as the HDL source set. Then regenerate the tier
report and run `make signoff-check signoff-tests`.

Item 5 follows the route too: run `python3 flow/corner_evidence.py --write`,
then set the STA citations' `content_hash` to the DEF digest, the agreement
citation's to the report's `provenance.input.content_hash`, and re-pin the
files in `physical_record_sha256`. For item 6, review the statement against
the changed table and update both hashes.

When the netlists change, copy them from `flow/build/` after `make flow-cpu`
(`synth-cpu/adderless_core_synth.v`, `cpu/hold/adderless_core_hold.v`) and take
the digests in `item1-inventory.json` from the flow records. Never copy a new
digest over an old netlist. Moving the `klt` pin also means updating
`pins.tools` in the item-9 inventory and regenerating all of the above.

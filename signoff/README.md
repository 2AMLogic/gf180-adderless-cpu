# signoff

The block manifest for the CPU and the tier report `klt signoff` grades from
it, with the `klt` pinned to commit `1d6a1014936f` in `layout/toolchain.json`.

**The report says `tier: null`, with 3 of 11 T1 items met. No tier is claimed.**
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
| 1 Design sources | `rtl/adderless_core.v`, `rtl/adderless_cpu.v`, the synthesis request and the two netlists in `flow/netlists/` (as synthesized, and hold-repaired), by the digests `flow/evidence/cpu-synth.json` and `cpu-hold.json` recorded | Synthesis is not re-run. Equivalence of netlist and RTL is not proved (#109) |
| 9 Testbenches shipped | The CPU benches in `item9-inventory.json`, the files they use, and each bench's `make` cold start | `make select-bench` needs the PDK and OpenROAD, and `make adder-ref-rtl` the PDK cell models. The mapped-netlist suites run only inside `make flow-cpu` and `make compare`, which exit 1 on the recorded `sta-min` hold miss (-0.002 ns), so no mapped run is a listed cold start. The cold starts ran at attestation; the check does not re-run them |
| 10 Repo hygiene | `LICENSE`, `README.md`, the target table, the verification and flow pages and the CI workflow, by raw bytes; the pin check and its failing cases | What the pages say |

Item 9 attests the benches listed and no others. Someone who adds a bench must
add it, with the files it uses, to the inventory; the check does not notice a
bench that was never listed.

## Unmet items

The tool's reason is `no_evidence` for all eight: the manifest cites nothing
for them.

| Item | Why it is unmet | Closes with |
|---|---|---|
| 2 Layout | The routed GDS is a build artifact. Its signoff citation is pending | #112 |
| 3 DRC clean | The CPU's DRC record and separate tap-distance measurement pass. The signoff citation is pending | #112 |
| 4 LVS clean | The CPU's LVS record matches signals and supplies. The signoff citation is pending | #112 |
| 5 Corner verification vs a ratified spec | `cpu-sta-extracted.json` records hold, setup and `data_oe` release misses. The functional suite passes (`verification/evidence/cpu.json`) and covers the functional part of this item | #107, then #114 |
| 6 Monte Carlo | No report, and no statement that no spec row is statistical | #114 |
| 7 Post-layout verification | No SDF-annotated run on a routed netlist | #113 |
| 8 Characterization report | No report | #115 |
| 11 Power delivery | The CPU supply ERC passes. The signoff citation is pending | #112 |

## The drift check

`check_signoff.py` runs in the CI `signoff` job with no PDK and no simulator.
It fails when:

- a cited or attested file changes;
- the report no longer follows from the manifest, or was edited by hand;
- the manifest disagrees with the target table's status or rows;
- a netlist digest in the item-1 inventory differs from the flow record;
- `klt` itself fails.

`test_check_signoff.py` shows these failing on temporary copies.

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
    --format json > signoff/tier-report.json   # exit 3 is expected below T1
```

When the netlists change, copy them from `flow/build/` after `make flow-cpu`
(`synth-cpu/adderless_core_synth.v`, `cpu/hold/adderless_core_hold.v`) and take
the digests in `item1-inventory.json` from the flow records. Never copy a new
digest over an old netlist. Moving the `klt` pin also means updating
`pins.tools` in the item-9 inventory and regenerating all of the above.

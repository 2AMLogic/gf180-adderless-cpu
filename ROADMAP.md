# Roadmap

This project is an original, deliberately minimal 8-bit control processor with
no adder on the gf180mcu open PDK, designed and verified by AI agents driving
klayout-tools and the open-source flow ([README](README.md)). It is driving
toward a ratified specification under [`spec/`](spec/README.md), and then a CPU
whose every target-table row is backed by recorded evidence at T1
(sim-validated) on the klayout-tools design-evidence checklist (#3), including
the comparison against the same function built with an adder that shows what
leaving it out buys (#1). It is also a canary: where the tooling is awkward,
missing or wrong, the gap is filed against klayout-tools
([CLAUDE.md](CLAUDE.md)).

Status as of 2026-12-21, `main` @ `f983ff4`. This file orders the work. It is
not evidence and it is not the spec: the evidence of record is the committed
JSON under [`verification/evidence/`](verification/evidence/) and
[`flow/evidence/`](flow/evidence/), the stage of record is the Status block in
the [README](README.md#status), and the targets of record will be `spec/` once
it is ratified. `WORK_PLAN.md` is a generated snapshot of the tracker, not
direction.

## Where it stands

The README records `Design stage: spec` and `Area (measured, post-layout): not
yet measured`. Nothing of the CPU is designed, laid out or measured.

Done and evidenced on `main`, all of it on a 1-bit smoke register
([`rtl/smoke_reg.v`](rtl/smoke_reg.v)) that claims nothing about the CPU:

- **Verification harness** (#2). `make smoke` re-runs one cocotb test under
  Icarus through `klt` and checks that the committed record reproduces;
  `make smoke-control` requires the same test to fail on a mutant build. Pins:
  klayout-tools at commit `1d6a1014936f`, `cocotb==2.1.0`
  ([verification/README.md](verification/README.md)).
- **Implementation flow** (#18, #23). `make flow-smoke` takes the smoke
  register through synthesis, place-and-route, DRC, LVS and supply ERC from
  committed `klt` requests, with one evidence record per step. All three
  structural-power gates are met and DRC is clean with zero violations; that
  clean record supersedes an earlier one with 1,489 violations
  ([flow/README.md](flow/README.md), [layout/README.md](layout/README.md)).
- **CI** re-simulates the smoke test on every pull request and every push to
  `main`. It builds the pinned Icarus Verilog 13.0 and runs both `make smoke`
  and `make smoke-control`, so the committed testbench and its mutant run
  live, alongside the hermetic exit-code contract tests for the smoke and
  flow runners and the pin-consistency check
  ([ci.yml](.github/workflows/ci.yml)). Only the physical flow is left out:
  the live `make flow-smoke` lane needs Yosys, OpenROAD and an installed PDK
  and is run on a host that has them
  ([flow/README.md](flow/README.md#where-it-runs-and-why-not-in-ci)).

Not done on `main`:

- **No ratified spec.** [`spec/`](spec/README.md) holds a placeholder and the
  README target table is still labelled DRAFT. The target table and six
  decision records exist only in the open PR #6.
- **No CPU RTL, assembler, instruction-level simulator or CPU testbench.**
- **No CPU layout.** [`flow/request-par.json`](flow/request-par.json) is a
  starter with unfilled markers.
- **No open issue for any CPU implementation work.** The tracker holds the spec
  issue (#1), the T1 gap tracker (#3) and an automated digest (#22) that is
  not a work item.

## Now

- **Ratify the target spec** (#1, PR #6). One PR carries the target table and
  six decision records: instruction set, registers and state, I/O model,
  interrupt, tooling, timing and area. Ratification is that PR being merged
  after two independent reviews, engineering and market, by sessions that
  authored neither the PR nor the design, with each record's `Status:` line
  flipped from `proposed` to `RATIFIED` inside the PR
  ([CLAUDE.md](CLAUDE.md), ruling on #9). Both reviews have to be recorded
  at the PR's current head, and merging also needs the owner's sign-off. The
  operator's ruling of 2026-12-21 keeps #1 specification-first: the
  engineering review judges the spec only, meaning feasibility and whether
  each test can detect a failure, and the CPU implementation evidence that
  review asked for, F1 to F7, becomes #3's acceptance criteria, collected
  after the spec is ratified
  ([ruling](https://github.com/2AMLogic/gf180-adderless-cpu/pull/6#issuecomment-7917133880)).
  The verdicts, and the head they apply to, change with every push and every
  review, so this file does not restate them: the live status is on
  [PR #6](https://github.com/2AMLogic/gf180-adderless-cpu/pull/6).

Nothing else is in progress. Per #1, design work does not land before the spec.

## Next

Gated on #1 closing. The evidence to collect is listed on #3 as acceptance
criteria F1 to F7, each graded by the verification method in the ratified
target table. No implementation issue has been filed for any of it yet.

- **Assembler and instruction-level simulator in this repo**, agreeing with the
  RTL on every test program (README draft table; #3 F6).
- **CPU RTL and cocotb testbenches**, with archived traces for boundary
  behaviour and interrupt behaviour (#3 F1, F4). The harness pattern comes
  from gf180-dx7 by pinned reference ([CLAUDE.md](CLAUDE.md#harness-bootstrap),
  [verification/README.md](verification/README.md)).
- **Adder exclusion shown structurally** on the mapped CPU, including the
  program counter and stack logic (#3 F2).

The README's `Design stage` follows its own ladder: one token for what this
repo has produced and recorded evidence for. Recorded CPU simulation evidence
is enough for it to move from `spec` to `schematic-sim`. That step does not
wait for a layout, and `Area (measured, post-layout)` stays `not yet measured`
through it ([README](README.md#status)).

## Later

- **CPU implementation flow**: fill in the starter place-and-route request and
  carry the CPU through the same five steps and three power gates the smoke
  register passed ([flow/README.md](flow/README.md)). On `main`, changing the
  starter's power settings to the smoke's DRC-clean ones is recorded as a
  decision about the real block, not a doc fix.
- **Peripheral bus timing and extracted clock closure** on the routed CPU
  (#3 F3, F5).
- **Routed CPU area**: a DRC-clean, LVS-matched placement core, measured
  against the area target (#3 F7). Only then does the README's
  `Area (measured, post-layout)` field take a number, and only this repo's
  own committed measurement. `Design stage` is not tied to that measurement:
  it moves along the README ladder as the evidence for each rung is recorded
  ([README](README.md#status)).
- **The with-adder comparison**: #1 has the spec name the baseline and the
  metric; the measurement itself is later work.
- **Request the T1 tier award** on #3 once its items are evidenced.

## Blocked and waiting

- **#3, the T1 gap tracker**, is `loom:blocked`. The spec issue (#1) gates
  every item that grades against a ratified spec, and the tracker stays
  blocked until the tier award itself is requested on it.
- **All CPU implementation work** waits on PR #6 merging.
- **PR #6** merges only with the independent engineering and market reviews
  recorded at its current head and with the owner's sign-off. A code-review
  verdict does not stand in for the engineering review (ruling on #9). Which
  of those it is waiting on at a given moment is on
  [PR #6](https://github.com/2AMLogic/gf180-adderless-cpu/pull/6), not in
  this file.

## Not planned

- **An adder, a multiplier, or an ADD instruction "just this once".** If a
  program needs arithmetic, this is the wrong chip
  ([README](README.md#status), [CLAUDE.md](CLAUDE.md)).
- **Compatibility with, or copying from, any historical part**: no opcode
  map, die layout, masks or manual text, and no compatibility claim.
- **An analog half.** This is a digital block ([CLAUDE.md](CLAUDE.md)).
- **Relaxing the ratified spec to make a result pass.** A spec change is a
  new decision record under `spec/`.
- **Deleting a recorded result.** Evidence is append-only; a result is
  superseded by a later record that says why.
- **Merging the spec as `proposed` and ratifying in a follow-up** (ruled out
  on #9), or **splitting the spec into six issues** (rejected on #1).
- **The live flow lane as a CI job**, for the reasons in
  [flow/README.md](flow/README.md#where-it-runs-and-why-not-in-ci).

## Open direction questions

1. The README's design-stage ladder ends at `silicon` and `measurements/` is
   "empty until tape-out", but the only tracked goal is T1 (sim-validated) on
   #3. Is a tape-out of this block intended, and if not, which rung of the
   ladder is the stopping point the Architect should plan to?
2. Once PR #6 merges, what order should the implementation issues take: the
   assembler and instruction-level simulator first as the reference the RTL
   is checked against, or the RTL first?
3. `yosys` and `openroad` come from the host `PATH` and are recorded, not
   pinned, and check mode compares their build strings verbatim. Should the
   CPU's flow evidence require pinned engine builds before any timing or area
   claim is recorded?
4. The README draft table carries stretch values (12-bit program address,
   3.3 V and 5 V supply, a faster clock, a smaller core). After the targets
   are met, is pursuing the stretch column work the Architect should propose,
   or is it recorded for reference only?

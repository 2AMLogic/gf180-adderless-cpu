# Work Plan

Backlog snapshot from current GitHub label state, maintained by the Guide role.

The body below is a snapshot of GitHub label state as of the last merged docs-maintenance PR — it may lag live labels until the next one merges. The `_Generated:` stamp at the top of the generated region dates the snapshot; `git log -1 -- WORK_PLAN.md` finds the merge that wrote it.

<!-- Maintained automatically by the Guide triage agent. Manual edits are fine but may be overwritten. -->

<!-- guide:plan-body:start -->
_Generated: 2026-12-25T08:00:45Z (snapshot; compare against live labels)_
## Operator Attention: Merge-Risk-Hold Pileup

Judge-approved PRs under a hold (`loom:blocked` or `loom:operator`) — a human merge decision, or the prerequisite shown, is missing.

_None._

## Very Important

`loom:very-important` (one counts per workspace); every stage takes these first.

_None._

## Important

`loom:important`; taken before unlabelled work.

- **#65**: Write the cycle-accurate instruction-level simulator from the ratified records
- **#66**: Write the CPU core RTL and a directed cocotb testbench from the ratified records

## Ready

Human-approved issues (`loom:issue`) ready for implementation — excluding held (`loom:blocked`/`loom:operator`/`loom:frozen`), `loom:building`, and issues with an open linked PR (native admission `OPEN_PR`; listed under Issues with Open PRs).

- **#64**: Write the assembler for the ratified instruction set, with cycle-count listings
- **#65**: Write the cycle-accurate instruction-level simulator from the ratified records
- **#66**: Write the CPU core RTL and a directed cocotb testbench from the ratified records
- **#67**: Build the mapped-netlist no-adder checker and prove it on small test circuits
- **#70**: Remove the placeholder package.json whose test and check:ci scripts pass without running anything

## Issues with Open PRs (Not Dispatchable)

`loom:issue` issues an open linked PR already holds — native admission would refuse them (`OPEN_PR`); listed with the PR and its stage, not counted above.

_None._

## In Progress

Issues currently being built (`loom:building`).

_None._

## PRs Awaiting Review

PRs waiting on Judge (`loom:review-requested`).

_None._

## Approved (Awaiting Merge)

PRs that passed review (`loom:pr`); unmarked PRs are queued for Champion auto-merge, PRs marked `*(held …)*` are not (the hold decides).

_None._

## Proposed

Issues carrying `loom:curated`.

- **#64**: Write the assembler for the ratified instruction set, with cycle-count listings *(curated)*
- **#65**: Write the cycle-accurate instruction-level simulator from the ratified records *(curated)*
- **#66**: Write the CPU core RTL and a directed cocotb testbench from the ratified records *(curated)*
- **#67**: Build the mapped-netlist no-adder checker and prove it on small test circuits *(curated)*
- **#68**: Add the agreement suite: compare simulator and RTL traces cycle by cycle *(curated)* *(held)*

## Proposed (Architect / Hermit)

- **#70**: Remove the placeholder package.json whose test and check:ci scripts pass without running anything *(hermit)*

## Epics

_None._

## Backlog Balance

| Bucket | Count |
|------|-------|
| Operator merge-risk holds | 0 |
| Very important | 0 |
| Important | 2 |
| Ready (`loom:issue`, net of holds/building/open-linked-PRs) | 5 |
| In Progress (`loom:building`) | 0 |
| Held, no other bucket | 3 |
| PRs awaiting review | 0 |
| Approved PRs awaiting merge | 0 |
| Curated | 5 |
| Architect / Hermit proposals | 1 |
| Active epics | 0 |
<!-- guide:plan-body:end -->

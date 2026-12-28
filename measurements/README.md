# measurements

Append-only evidence from verified design runs before tape-out and
silicon characterization after tape-out. Record the DRC-clean, LVS-matched
CPU core outline and measurement boundary (DR-0006), the with-adder
comparison results and the supporting flow revisions here.

## CPU placement core

`make flow-cpu-par-write` records the placement outline against DR-0006 row
10. Each new `cpu-core-area-<date>-<digest>.json` embeds that run's seven
physical-flow step records under `evidence`. The digest covers the complete
measurement and its evidence, so separate attempts on the same day retain
their supporting data. The latest `flow/evidence/cpu-area.json` identifies
the measurement used in check mode. An achieved area requires a completed
route of the identified hold repair, clean DRC and matching LVS.

The original `cpu-core-area-2026-12-28.json` records an attempted outline.
Before a new write replaces its latest step files, the runner copies their
contents into a measurement bundle alongside this original.

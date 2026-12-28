# measurements

Append-only evidence from verified design runs before tape-out and
silicon characterization after tape-out. Record the DRC-clean, LVS-matched
CPU core outline and measurement boundary (DR-0006), the with-adder
comparison results and the supporting flow revisions here.

Records:

- `cpu-core-area-<date>.json`: the routed CPU placement core outline
  (width × height) against DR-0006 row 10, written by
  `make flow-cpu-par-write` (issue #86). One file per run, never edited;
  `establishes_achieved_area` is `true` only when that run's layout was
  DRC-clean and LVS-matched, otherwise the outline is the attempted one.

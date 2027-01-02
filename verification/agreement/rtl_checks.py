"""Trace checks shared by the cocotb agreement modules (issue #136).

``verification/test_agreement.py`` runs the suite on the product core and
``variants/adder_ref/test_adder_ref_agreement.py`` on the adder-ref
baseline.  Each has its own bench, simulator and cases; how a trace is
taken from a bench, how a refusal is recognized, how both traces are held
to the record's rows and how an altered trace must be rejected are the
same for both cores, and are here once.

No cocotb test is registered here, and nothing here imports cocotb: a
bench is whatever has ``boot``, ``cycle`` and ``n`` (``rtl_bench.TraceBench``
or a subclass).  Standard library only.
"""

import re

from . import compare

UNWRITTEN = re.compile(r"reads R\d before writing it")


async def rtl_trace(bench, run):
    """Boot the run's image and run its cycles on the RTL.

    -> (rows, (cycle, message) | None): the second item when the
    scoreboard refused a read of an unwritten register.
    """
    await bench.boot(run.image(), run.schedule.env())
    rows = []
    try:
        for _ in range(run.cycles):
            rows.append(await bench.cycle())
    except AssertionError as error:
        if not UNWRITTEN.search(str(error)):
            raise
        return rows, (bench.n, str(error).splitlines()[0])
    return rows, None


def both_hold_the_record(sim_rows, rtl_rows, run):
    for side, rows in (("simulator", sim_rows), ("RTL", rtl_rows)):
        problem = compare.check_rows(rows, run.rows, f"{run} {side} trace")
        assert problem is None, problem


def renumber(rows):
    for i, row in enumerate(rows):
        row["cycle"] = i + 1
    return rows


def without_cycle(row):
    return {k: v for k, v in row.items() if k != "cycle"}


def first_change(rows):
    """Index of the first row after one that differs from it (in any
    field but the cycle number)."""
    for i in range(1, len(rows) - 1):
        if without_cycle(rows[i]) != without_cycle(rows[i - 1]):
            return i
    raise AssertionError("no row differs from the one before it")


def rejects(sim, altered, kind, cycle, field=None, what=""):
    verdict = compare.compare(sim, altered, what)
    assert not verdict.ok, f"{what}: the comparator accepted an altered trace"
    assert verdict.kind == kind, f"{what}: {verdict.reason}"
    assert verdict.cycle == cycle, f"{what}: {verdict.reason}"
    if field is not None:
        assert verdict.field == field, f"{what}: {verdict.reason}"
        assert f"field {field}" in verdict.reason, verdict.reason
    return verdict

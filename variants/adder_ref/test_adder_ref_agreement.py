"""The agreement suite on the adder-ref core (DR-0006, issue #87).

verification/test_agreement.py's shape on the adder-ref RTL and its
mapped netlist: every program of agreement_ref.LOADED -- the product
suite's 23 canonical programs and the ADD programs -- runs on the
adder-ref simulator (in-process, agreement_ref.simulate) and on this
core from the same image, reset, IRQ schedule and bus drivers; the two
traces must agree on every field of every cycle and hold the rows their
manifest gives.  One cocotb test per program, then the comparator's
negative controls on real traces and the suite's opcode coverage.

With ADDERLESS_TRACE_DIR set, agreement_ref.sim_records() supplies the
simulator's trace files (the flow writes them) and this module writes
the core's; the flow then checks the core's traces of the shared
programs against the product's committed ones and the ADD programs'
against variants/adder_ref/traces/.
"""

import copy
import os
import re
import sys

import cocotb

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "..", "..", "verification"))
sys.path.insert(0, HERE)

import agreement_ref  # noqa: E402
from agreement import compare, suite, traces  # noqa: E402
from ref_bench import RefTraceBench  # noqa: E402

LOADED = agreement_ref.LOADED
TRACE_DIR = os.environ.get("ADDERLESS_TRACE_DIR")
UNWRITTEN = re.compile(r"reads R\d before writing it")


async def rtl_trace(bench, run):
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


async def check_program(dut, program):
    bench = RefTraceBench(dut)
    records, compared = [], 0
    for run in program.runs:
        what = f"{run}"
        sim = agreement_ref.simulate(run)
        rtl_rows, refusal = await rtl_trace(bench, run)
        if run.expect == suite.UNWRITTEN_READ:
            assert isinstance(sim.error, agreement_ref.adder_ref_sim.UnwrittenRead), (
                f"{what}: the simulator did not refuse the program ({sim.error!r})")
            assert refusal is not None, (
                f"{what}: the RTL read a register before its first write "
                f"and the test did not fail")
            assert sim.refused == refusal[0], (
                f"{what}: the simulator refused at cycle {sim.refused}, "
                f"the RTL at {refusal[0]}")
            records.append(traces.record(run, run.image(), run.expect,
                                         rtl_rows, refusal))
            continue
        assert sim.error is None, f"{what}: the simulator refused: {sim.error}"
        assert refusal is None, f"{what}: {refusal}"
        records.append(traces.record(run, run.image(), suite.AGREE, rtl_rows))
        verdict = compare.compare(sim.rows, rtl_rows, what)
        assert verdict.ok, verdict.reason
        both_hold_the_record(sim.rows, rtl_rows, run)
        compared += len(rtl_rows)
    if TRACE_DIR:
        traces.write(TRACE_DIR, program.name, "rtl", records)
    return compared


def _program_test(program):
    async def test(dut):
        compared = await check_program(dut, program)
        assert compared > 0 or program.runs[0].expect == suite.UNWRITTEN_READ
    test.__name__ = test.__qualname__ = f"agree_{program.name}"
    test.__doc__ = ", ".join(r.case or "the run" for r in program.runs[:1])
    if len(program.runs) > 1:
        test.__doc__ = f"{len(program.runs)} runs, {program.runs[0].case} onward"
    return cocotb.test()(test)


for _program in LOADED.programs.values():
    globals()[f"agree_{_program.name}"] = _program_test(_program)


def renumber(rows):
    for i, row in enumerate(rows):
        row["cycle"] = i + 1
    return rows


def without_cycle(row):
    return {k: v for k, v in row.items() if k != "cycle"}


def first_change(rows):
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


@cocotb.test()
async def comparator_rejects_altered_traces(dut):
    """Negative controls on the ADD traces: an altered core trace fails,
    and the report names the cycle and the field."""
    bench = RefTraceBench(dut)
    for name in ("add_admission", "add_loop", "add_irq"):
        run = LOADED.program(name).runs[0]
        sim = agreement_ref.simulate(run)
        rtl, refusal = await rtl_trace(bench, run)
        assert refusal is None and compare.compare(sim.rows, rtl, name).ok
        rows, m = rtl, len(rtl) // 2
        what = f"{name}"
        # A carry lost: the byte after an ADD differs.
        altered = copy.deepcopy(rows)
        k = next(i for i, row in enumerate(rows) if row["byte"] in
                 range(0x71, 0x78)) + 1
        altered[k]["a"] ^= 1
        rejects(sim.rows, altered, "field", rows[k]["cycle"], "a",
                what=f"{what}, a sum bit flipped")
        altered = copy.deepcopy(rows)
        altered[k]["c"] ^= 1
        rejects(sim.rows, altered, "field", rows[k]["cycle"], "c",
                what=f"{what}, the carry flag flipped")
        altered = copy.deepcopy(rows)
        altered[m]["z"] ^= 1
        rejects(sim.rows, altered, "field", rows[m]["cycle"], "z",
                what=f"{what}, z flipped")
        # One cycle short: a row is missing and the last repeats.
        k = first_change(rtl)
        last = dict(rows[-1], cycle=rows[-1]["cycle"] + 1)
        rejects(sim.rows, renumber(copy.deepcopy(rows[:k] + rows[k + 1:] + [last])),
                "missing_row", rows[k]["cycle"], what=f"{what}, shifted")
        rejects(sim.rows, rows[:-3], "early_end", None, what=f"{what}, early end")


@cocotb.test()
async def suite_covers_every_opcode(dut):
    """The suite's programs fetch every opcode byte on this core: all 206
    defined (the seven ADD bytes among them) and all 50 reserved."""
    opcodes, rows = set(), 0
    for run in LOADED.runs():
        sim = agreement_ref.simulate(run)
        if run.expect == suite.UNWRITTEN_READ:
            continue
        assert sim.error is None, f"{run}: {sim.error}"
        opcodes |= sim.opcodes
        rows += len(sim.rows)
    missing = sorted(set(range(256)) - opcodes)
    assert not missing, f"no program fetches {missing}"
    assert len(LOADED.shared) == 23 and len(LOADED.add) >= 7, (
        f"{len(LOADED.shared)} shared, {len(LOADED.add)} ADD programs")
    assert rows > 2000, f"{rows} rows: the suite shrank"

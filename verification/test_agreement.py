"""The DR-0005 agreement suite (issue #68).

Every program of verification/agreement/suite.json runs here twice: in
the simulator (in-process, sim/) and on the RTL, from the same image,
reset, IRQ schedule and bus drivers.  The two traces must agree on every
field of every cycle (agreement.compare), and both must hold the rows the
decision records give for them (suite.json, "rows").

One cocotb test per program, then the comparator's negative controls on
real traces and the suite's coverage.  tools/agreement.py runs this
module through klt and sets ADDERLESS_TRACE_DIR to collect the RTL traces.
"""

import copy
import os
import re

import cocotb

from agreement import compare, suite, traces
from agreement.rtl_bench import TraceBench

LOADED = suite.Suite()
TRACE_DIR = os.environ.get("ADDERLESS_TRACE_DIR")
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


async def check_program(dut, program):
    """Run every run of ``program`` on both sides and compare."""
    bench = TraceBench(dut)
    records, compared = [], 0
    for run in program.runs:
        what = f"{run}"
        sim = suite.simulate(run)
        rtl_rows, refusal = await rtl_trace(bench, run)
        if run.expect == suite.UNWRITTEN_READ:
            assert isinstance(sim.error, suite.sim.UnwrittenRead), (
                f"{what}: the simulator did not refuse the program "
                f"({sim.error!r})")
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
        written = traces.read(traces.path(TRACE_DIR, program.name, "rtl"))
        assert written == {"program": program.name, "runs": records}, (
            f"{program.name}: the RTL trace file does not read back as written")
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


@cocotb.test()
async def comparator_rejects_altered_traces(dut):
    """Negative controls: an altered RTL trace fails, and the report
    names the cycle and the field."""
    bench = TraceBench(dut)
    for name in ("taken_jz", "helper_ret", "helper_early_rei", "first_write"):
        program = LOADED.program(name)
        run = program.runs[0]
        sim = suite.simulate(run)
        rtl, refusal = await rtl_trace(bench, run)
        assert refusal is None and compare.compare(sim.rows, rtl, name).ok
        rows, n = rtl, len(rtl)
        k, m = first_change(rtl), n // 2
        what = f"{name}"

        # 1. Shifted one cycle ahead with the same final state: a row is
        #    missing in the middle and the last row is repeated.
        last = dict(rows[-1], cycle=rows[-1]["cycle"] + 1)
        assert without_cycle(last) == without_cycle(rows[-1])
        rejects(sim.rows, renumber(copy.deepcopy(rows[:k] + rows[k + 1:] + [last])),
                "missing_row", rows[k]["cycle"], what=f"{what}, shifted")

        # 2. An extra row in the middle, the same length.
        rejects(sim.rows,
                renumber(copy.deepcopy(rows[:k] + [dict(rows[k - 1])] + rows[k:-1])),
                "extra_row", rows[k]["cycle"], what=f"{what}, extra row")

        # 3. A flipped bit in the middle, field by field.
        for field in ("c", "z", "ie", "saved_c", "pc", "addr", "a", "strobe",
                      "select"):
            altered = copy.deepcopy(rows)
            altered[m][field] ^= 1
            rejects(sim.rows, altered, "field", rows[m]["cycle"], field,
                    what=f"{what}, {field} flipped")
        altered = copy.deepcopy(rows)
        altered[m]["bus_owner"] = "port3"
        rejects(sim.rows, altered, "field", rows[m]["cycle"], "bus_owner",
                what=f"{what}, a second driver named")
        altered = copy.deepcopy(rows)
        altered[m]["byte"] = 0xE3 if altered[m]["byte"] is None else None
        rejects(sim.rows, altered, "field", rows[m]["cycle"], "byte",
                what=f"{what}, byte consumed or not")

        # 4. Ends early, goes on late, starts late, is empty.
        rejects(sim.rows, rows[:-3], "early_end", None, what=f"{what}, early end")
        rejects(sim.rows, rows + [last], "late_end", None, what=f"{what}, late end")
        rejects(sim.rows, rows[1:], "start", rows[1]["cycle"],
                what=f"{what}, late start")
        rejects(sim.rows, [], "empty", None, what=f"{what}, empty")
        rejects([], rows, "empty", None, what=f"{what}, no simulator trace")

        # 5. An unknown bit in a defined value.
        altered = copy.deepcopy(rows)
        altered[m]["a"] = "xxxxxxxx"
        rejects(sim.rows, altered, "unknown", rows[m]["cycle"], "a",
                what=f"{what}, unknown bits")

        # 6. Validity: a written register or a valid stack entry reported
        #    as never written / invalid.
        for slot, field in (("r", "r[0]"), ("stack", "stack[0]")):
            written = [i for i, row in enumerate(rows) if row[slot][0] is not None]
            if not written:
                continue
            altered = copy.deepcopy(rows)
            altered[written[0]][slot][0] = None
            rejects(sim.rows, altered, "validity", rows[written[0]]["cycle"],
                    field, what=f"{what}, {slot} validity")


@cocotb.test()
async def suite_covers_every_opcode(dut):
    """The suite's programs fetch every opcode byte: all 206 defined and
    all 50 reserved.  A suite that compared nothing cannot pass."""
    opcodes, rows = set(), 0
    for run in LOADED.runs():
        sim = suite.simulate(run)
        if run.expect == suite.UNWRITTEN_READ:
            continue
        assert sim.error is None, f"{run}: {sim.error}"
        opcodes |= sim.opcodes
        rows += len(sim.rows)
    missing = sorted(set(range(256)) - opcodes)
    assert not missing, f"no program fetches {missing}"
    assert len(LOADED.programs) >= 24 and rows > 2000, (
        f"{len(LOADED.programs)} programs, {rows} rows: the suite shrank")

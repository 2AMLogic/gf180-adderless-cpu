"""Hermetic tests of the agreement suite's own tools (issue #68).

No simulator, cocotb or venv: the comparator against altered copies of
the committed traces (the negative controls of DR-0005 method 1, on real
traces), the manifest (every program assembles, the suite fetches every
opcode byte), and the committed evidence: the simulator's trace files
must reproduce from the manifest with standard-library Python alone, the
RTL's must agree with them, and both must hold the records' rows.  Then
the trace checks both cocotb modules share (agreement/rtl_checks.py), on a
stand-in bench.

Run: python3 -I -B -m unittest discover -s verification -p "test_agreement_*.py" -t verification
"""

import ast
import asyncio
import copy
import json
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from agreement import compare, rtl_checks, suite, traces  # noqa: E402

LOADED = suite.Suite()
RESERVED = ([0x80 | c << 3 | a for c in (5, 6, 7) for a in range(8)]
            + [0xC1 | r << 1 for r in range(8)]
            + list(range(0xE6, 0xF0)) + list(range(0xF8, 0x100)))
ALIASES = list(range(0x71, 0x78)) + list(range(0x79, 0x80))


def committed(name, side):
    return traces.read(traces.path(suite.TRACES, name, side))["runs"]


class Comparator(unittest.TestCase):
    def setUp(self):
        self.sim = committed("helper_ret", "sim")[0]["rows"]
        self.rtl = committed("helper_ret", "rtl")[0]["rows"]
        assert len(self.sim) == 29

    def rejects(self, altered, kind, cycle, field=None):
        verdict = compare.compare(self.sim, altered)
        self.assertFalse(verdict.ok)
        self.assertEqual((verdict.kind, verdict.cycle), (kind, cycle), verdict.reason)
        if field is not None:
            self.assertEqual(verdict.field, field, verdict.reason)
            self.assertIn(f"field {field}", verdict.reason)
        return verdict

    def test_identical_traces_agree(self):
        self.assertTrue(compare.compare(self.sim, self.rtl).ok)

    def test_one_cycle_shift_with_the_same_final_state_fails(self):
        k = 6
        last = dict(self.rtl[-1], cycle=self.rtl[-1]["cycle"] + 1)
        altered = self.rtl[:k] + self.rtl[k + 1:] + [last]
        for i, row in enumerate(altered):
            row["cycle"] = i + 1
        without = lambda r: {x: v for x, v in r.items() if x != "cycle"}  # noqa: E731
        self.assertEqual(without(altered[-1]), without(self.rtl[-1]))
        self.rejects(altered, "missing_row", self.sim[k]["cycle"])

    def test_an_extra_row_in_the_middle_fails(self):
        k = 6
        altered = copy.deepcopy(self.rtl[:k] + [dict(self.rtl[k - 1])] + self.rtl[k:-1])
        for i, row in enumerate(altered):
            row["cycle"] = i + 1
        self.rejects(altered, "extra_row", self.sim[k]["cycle"])

    def test_a_flipped_flag_bit_names_the_cycle_and_field(self):
        for field in ("c", "z", "ie", "saved_c", "pc", "ack", "strobe", "select"):
            altered = copy.deepcopy(self.rtl)
            altered[14][field] ^= 1
            self.rejects(altered, "field", 15, field)

    def test_an_early_end_a_late_end_and_a_late_start_fail(self):
        self.rejects(self.rtl[:-4], "early_end", None)
        last = dict(self.rtl[-1], cycle=30)
        self.rejects(self.rtl + [last], "late_end", None)
        self.rejects(self.rtl[1:], "start", 2)

    def test_an_unknown_bit_in_a_defined_value_fails(self):
        altered = copy.deepcopy(self.rtl)
        altered[14]["a"] = "xxxxxxxx"
        self.rejects(altered, "unknown", 15, "a")
        altered = copy.deepcopy(self.rtl)
        altered[20]["stack"][0] = "0000000x0"
        self.rejects(altered, "unknown", 21, "stack[0]")

    def test_validity_is_compared_not_masked(self):
        altered = copy.deepcopy(self.rtl)
        altered[9]["stack"][0] = None
        self.rejects(altered, "validity", 10, "stack[0]")
        sim = committed("first_write", "sim")[0]["rows"]
        rtl = committed("first_write", "rtl")[0]["rows"]
        altered = copy.deepcopy(rtl)
        altered[3]["r"][0] = 0xFF           # a written register: compared
        self.assertEqual(compare.compare(sim, altered).kind, "field")
        altered = copy.deepcopy(rtl)
        altered[1]["r"][0] = 0xFF           # not yet written on either side: masked
        self.assertTrue(compare.compare(sim, altered).ok)

    def test_nothing_compared_is_not_agreement(self):
        for empty in (compare.compare(self.sim, []), compare.compare([], self.rtl)):
            self.assertFalse(empty.ok)
            self.assertEqual(empty.kind, "empty")
            self.assertIn(empty.kind, compare.BLOCKING)
        bad = copy.deepcopy(self.rtl)
        del bad[3]["saved_c"]
        self.assertEqual(compare.compare(self.sim, bad).kind, "schema")

    def test_the_records_rows_hold_for_both_committed_traces(self):
        for run in LOADED.runs():
            if not run.rows:
                continue
            name = run.program.name
            for side in traces.SIDES:
                rows = committed(name, side)[run.index]["rows"]
                problem = compare.check_rows(rows, run.rows, f"{run} {side}")
                self.assertIsNone(problem, problem)


class Manifest(unittest.TestCase):
    def test_every_program_assembles_and_the_simulator_runs_it(self):
        self.assertEqual(len(LOADED.programs), 24)
        opcodes = set()
        for run in LOADED.runs():
            self.assertEqual(len(run.image()), 2048)
            result = suite.simulate(run)
            if run.expect == suite.UNWRITTEN_READ:
                self.assertIsInstance(result.error, suite.sim.UnwrittenRead, str(run))
                continue
            self.assertIsNone(result.error, f"{run}: {result.error}")
            self.assertTrue(compare._schema(result.rows, "sim") is None)
            opcodes |= result.opcodes
        self.assertEqual(opcodes, set(range(256)))   # 206 defined and 50 reserved

    def test_the_families_name_the_right_bytes(self):
        halted = [run.patches[0][1] for run in LOADED.program("reserved_halt").runs]
        self.assertEqual(halted, RESERVED)
        self.assertEqual(len(set(halted)), 50)
        for run in LOADED.program("reserved_halt").runs:
            self.assertTrue(suite.sim.is_reserved(run.patches[0][1]))
        self.assertEqual([r.patches[0][1] for r in LOADED.program("shift_alias").runs],
                         ALIASES)
        self.assertEqual(len(ALIASES), 14)
        for run in LOADED.program("shift_alias").runs:
            self.assertFalse(suite.sim.is_reserved(run.patches[0][1]))
        self.assertEqual(
            [r.patches[0] for r in LOADED.program("reserved_wrap").runs][:1] *
            1 + [r.patches[0] for r in LOADED.program("reserved_wrap").runs][-1:],
            [(0x7FF, RESERVED[0]), (0x7FF, RESERVED[-1])])

    def test_a_read_before_the_first_write_fails_on_both_sides(self):
        for name in ("unwritten_read", "unwritten_read_alu"):
            result = suite.simulate(LOADED.program(name).runs[0])
            self.assertEqual((type(result.error).__name__, result.refused),
                             ("UnwrittenRead", 1), name)
            rtl = committed(name, "rtl")[0]
            self.assertEqual((rtl["outcome"], rtl["refused"]), ("unwritten_read", 1))
            self.assertIn("before writing it", rtl["error"])

    def test_the_assembler_refuses_the_reserved_bytes(self):
        for byte in (RESERVED[0], RESERVED[24], RESERVED[32], RESERVED[-1]):
            with self.assertRaises(suite.asm.AsmError):
                suite.asm.assemble(f".org 0x100\n.byte {byte:#04x}\n")


class Evidence(unittest.TestCase):
    def test_the_simulator_traces_reproduce_from_the_manifest(self):
        with tempfile.TemporaryDirectory() as scratch:
            for name in LOADED.programs:
                traces.write(scratch, name, "sim",
                             traces.sim_records(LOADED.program(name)))
            for name in LOADED.programs:
                fresh = traces.read(traces.path(scratch, name, "sim"))
                self.assertEqual(fresh, traces.read(traces.path(suite.TRACES, name, "sim")),
                                 name)

    def test_the_rtl_traces_agree_with_the_simulator_s(self):
        rows = 0
        for run in LOADED.runs():
            s = committed(run.program.name, "sim")[run.index]
            r = committed(run.program.name, "rtl")[run.index]
            verdict, problem = traces.between(s, r, str(run))
            self.assertIsNone(problem, problem)
            if verdict is not None:
                self.assertTrue(verdict.ok, verdict.reason)
                rows += len(r["rows"])
            self.assertEqual(r["image_sha256"], suite.image_sha256(run.image()))
        self.assertGreater(rows, 1800)

    def test_verify_passes_on_the_committed_traces_and_blocks_on_nothing(self):
        names = list(LOADED.programs)
        status, reasons, rows = traces.verify(suite.TRACES, suite.TRACES, names)
        self.assertEqual((status, reasons), ("PASS", []))
        self.assertGreater(rows, 1800)
        with tempfile.TemporaryDirectory() as scratch:
            self.assertEqual(traces.verify(scratch, suite.TRACES, names)[0], "BLOCKED")
            traces.path(scratch, names[0], "sim").write_text(traces.read(
                traces.path(suite.TRACES, names[0], "sim")) and json.dumps(
                traces.read(traces.path(suite.TRACES, names[0], "sim"))), encoding="utf-8")
            self.assertEqual(traces.verify(scratch, suite.TRACES, names)[0], "BLOCKED")
            for side in traces.SIDES:
                traces.path(scratch, names[0], side).write_text(
                    traces.path(suite.TRACES, names[0], side).read_text(encoding="utf-8"),
                    encoding="utf-8")
            self.assertEqual(traces.verify(scratch, suite.TRACES, names)[0], "FAIL")

    def test_trace_files_read_back_as_written(self):
        runs = committed("stack", "rtl")
        text = traces.dump("stack", runs)
        self.assertEqual(json.loads(text), {"program": "stack", "runs": runs})
        self.assertEqual(text, traces.path(suite.TRACES, "stack", "rtl").read_text(
            encoding="utf-8"))


class StandInBench:
    """What rtl_checks.rtl_trace needs of a bench: boot, cycle and n.  Its
    scoreboard fails at cycle ``fail_at`` with ``message``."""

    def __init__(self, fail_at=None, message=""):
        self.fail_at, self.message, self.n = fail_at, message, None

    async def boot(self, image, env):
        self.booted, self.n = (image, env), 0

    async def cycle(self):
        self.n += 1
        if self.n == self.fail_at:
            raise AssertionError(self.message)
        return {"cycle": self.n}


class RtlChecks(unittest.TestCase):
    """agreement/rtl_checks.py (issue #136): the one copy both cocotb
    modules take a trace and judge a rejection with."""

    SHARED = {"rtl_trace", "both_hold_the_record", "renumber", "without_cycle",
              "first_change", "rejects"}
    MODULES = (HERE / "test_agreement.py",
               HERE.parent / "variants" / "adder_ref" / "test_adder_ref_agreement.py")

    def setUp(self):
        self.run_ = LOADED.program("helper_ret").runs[0]
        self.sim = committed("helper_ret", "sim")[0]["rows"]
        self.rtl = committed("helper_ret", "rtl")[0]["rows"]

    def trace(self, bench):
        return asyncio.run(rtl_checks.rtl_trace(bench, self.run_))

    def test_both_cocotb_modules_import_the_checks_and_define_none(self):
        for path in self.MODULES:
            tree = ast.parse(path.read_text(encoding="utf-8"))
            imported = {alias.name for node in tree.body
                        if isinstance(node, ast.ImportFrom)
                        and node.module == "agreement.rtl_checks"
                        for alias in node.names}
            bound = {node.name for node in ast.walk(tree)
                     if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))}
            bound |= {target.id for node in ast.walk(tree)
                      if isinstance(node, ast.Assign) for target in node.targets
                      if isinstance(target, ast.Name)}
            self.assertFalse(bound & (self.SHARED | {"UNWRITTEN"}), path.name)
            self.assertLessEqual(
                {"rtl_trace", "both_hold_the_record", "first_change", "rejects",
                 "renumber"}, imported, path.name)
            self.assertLessEqual(imported, self.SHARED, path.name)

    def test_a_trace_is_one_row_per_cycle_of_the_booted_run(self):
        bench = StandInBench()
        rows, refusal = self.trace(bench)
        self.assertEqual(([row["cycle"] for row in rows], refusal),
                         (list(range(1, self.run_.cycles + 1)), None))
        self.assertEqual(bench.booted[0], self.run_.image())

    def test_an_unwritten_read_ends_the_trace_with_the_cycle_and_first_line(self):
        for bench_message in ("cycle 3: program reads R2 before writing it (MOV)",
                              "program reads R6 before writing it\nstate: ..."):
            rows, refusal = self.trace(StandInBench(3, bench_message))
            self.assertEqual(([row["cycle"] for row in rows], refusal),
                             ([1, 2], (3, bench_message.splitlines()[0])))

    def test_any_other_scoreboard_failure_is_not_a_refusal(self):
        for bench_message in ("cycle 3: two drivers on the bus",
                              "program reads RX before writing it",
                              "program reads PC before writing it"):
            with self.assertRaises(AssertionError) as caught:
                self.trace(StandInBench(3, bench_message))
            self.assertEqual(str(caught.exception), bench_message)

    def test_a_rejection_must_name_the_kind_the_cycle_and_the_field(self):
        m = len(self.rtl) // 2
        altered = copy.deepcopy(self.rtl)
        altered[m]["z"] ^= 1
        cycle = self.rtl[m]["cycle"]
        verdict = rtl_checks.rejects(self.sim, altered, "field", cycle, "z")
        self.assertEqual((verdict.ok, verdict.field), (False, "z"))
        for claim in (("missing_row", cycle, None), ("field", cycle + 1, "z"),
                      ("field", cycle, "c")):
            with self.assertRaises(AssertionError, msg=claim):
                rtl_checks.rejects(self.sim, altered, *claim)
        with self.assertRaises(AssertionError) as caught:
            rtl_checks.rejects(self.sim, self.rtl, "field", cycle, "z", "unaltered")
        self.assertIn("accepted an altered trace", str(caught.exception))

    def test_both_traces_must_hold_the_records_rows(self):
        rtl_checks.both_hold_the_record(self.sim, self.rtl, self.run_)
        last = max(cycle for cycle, _ in self.run_.rows)
        short = self.rtl[:last - 1]     # the record's last row is missing
        with self.assertRaises(AssertionError) as caught:
            rtl_checks.both_hold_the_record(self.sim, short, self.run_)
        self.assertIn("RTL trace", str(caught.exception))

    def test_the_first_change_skips_repeated_rows_and_renumbering_is_from_one(self):
        rows = [{"cycle": 7, "a": 0}, {"cycle": 8, "a": 0}, {"cycle": 9, "a": 1},
                {"cycle": 10, "a": 1}]
        self.assertEqual(rtl_checks.first_change(rows), 2)
        self.assertEqual(rtl_checks.without_cycle(rows[2]), {"a": 1})
        self.assertEqual([row["cycle"] for row in rtl_checks.renumber(rows)],
                         [1, 2, 3, 4])
        with self.assertRaises(AssertionError):
            rtl_checks.first_change([{"cycle": n, "a": 0} for n in range(1, 6)])


if __name__ == "__main__":
    unittest.main()

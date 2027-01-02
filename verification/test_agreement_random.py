"""Hermetic tests of the random programs (issue #104): the generator, the
defined end, the coverage table and the runner's verdicts.  No simulator,
cocotb or venv; test_random_programs.py is the RTL side.
"""

import contextlib
import copy
import io
import json
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent / "tools"))

import random_agreement as tool  # noqa: E402
from agreement import compare, coverage, randprog, suite  # noqa: E402

RECORD = json.loads(tool.RECORD.read_text(encoding="utf-8"))
CONTROL = json.loads(tool.CONTROL.read_text(encoding="utf-8"))
RUNS = {seed: randprog.generate(seed) for seed in tool.ALL_SEEDS}
RESULTS = {seed: suite.simulate(run) for seed, run in RUNS.items()}


class Generator(unittest.TestCase):
    def test_a_fresh_process_gives_the_same_image_and_schedule(self):
        code = (f"import sys; sys.path.insert(0, {str(HERE)!r}); "
                "from agreement import randprog; "
                "print([randprog.generate(s).digest() for s in (0, 7, 199)])")
        out = subprocess.run([sys.executable, "-I", "-B", "-c", code],
                             check=True, capture_output=True, text=True)
        self.assertEqual(out.stdout.strip(),
                         str([RUNS[s].digest() for s in (0, 7, 199)]))
        self.assertNotEqual(RUNS[0].image(), RUNS[7].image())

    def test_every_program_is_legal_and_halts_at_its_end(self):
        for seed, result in RESULTS.items():
            self.assertIsNone(result.error, f"seed {seed}: {result.error}")
            halted = [row["halt"] for row in result.rows]
            self.assertEqual(halted[-randprog.TAIL:], [1] * randprog.TAIL, seed)
            self.assertEqual(sum(halted), randprog.TAIL, seed)
            self.assertLess(len(halted), randprog.CYCLE_LIMIT + randprog.TAIL)

    def test_the_committed_record_is_of_these_programs(self):
        block = RECORD["provenance"]["random"]
        self.assertGreaterEqual(block["seed_count"], 200)
        self.assertEqual(block["programs"], {
            str(seed): {"sha256": run.digest(), "rows": run.cycles}
            for seed, run in RUNS.items()})
        self.assertEqual(block["rows_compared"],
                         sum(run.cycles for run in RUNS.values()))
        self.assertEqual(RECORD["passed_count"], len(tool.ALL_SEEDS))


class DefinedEnd(unittest.TestCase):
    def run_source(self, text, limit=200):
        program = suite.asm.assemble(text)
        image = bytearray(program.image)
        end = program.labels["end"]
        image[end] = randprog.RESERVED[0]
        data = {"requests": []}
        return randprog.run_to_end(bytes(image), data, end, random.Random(0),
                                   [0], limit), data

    def test_a_program_that_reaches_its_end(self):
        cycles, _ = self.run_source("NOP\nend: NOP\n")
        self.assertEqual(cycles, 2 + randprog.TAIL)

    def test_missing_the_end_fails(self):
        for text, why in (("top: JMP top\nend: NOP\n", "after 200 cycles"),
                          ("WAI\nend: NOP\n", "IE clear")):
            with self.assertRaisesRegex(randprog.EndError, why):
                self.run_source(text)
        # A halt anywhere but the end label.
        image = bytearray(suite.asm.assemble("NOP\n").image)
        image[1] = randprog.RESERVED[0]
        with self.assertRaisesRegex(randprog.EndError, "not at the end"):
            randprog.run_to_end(bytes(image), {}, 0x100, random.Random(0), [0])

    def test_a_wait_with_no_request_gets_one(self):
        _, data = self.run_source(
            "CALL on\nWAI\nend: NOP\non: REI\n.org 0x700\nREI\n")
        self.assertEqual(len(data["requests"]), 1)


class CoverageTable(unittest.TestCase):
    def test_every_required_item_is_reached_and_the_table_reproduces(self):
        seen = tool.coverage_of(tool.ALL_SEEDS)
        self.assertEqual(seen.missing(), [])
        self.assertEqual(seen.table(tool.TITLE),
                         tool.TABLE.read_text(encoding="utf-8"))

    def test_nothing_executed_misses_every_required_item(self):
        self.assertEqual(len(coverage.Coverage().missing()),
                         24 + 4 * 2 + 8 * 2 + 1)

    def test_the_mnemonics_are_those_of_every_defined_opcode(self):
        names = [coverage.mnemonic(op) for op in range(256)]
        self.assertEqual(names.count(None), 50)
        self.assertEqual(set(names) - {None}, set(coverage.MNEMONICS))
        self.assertEqual(set(coverage.MNEMONICS), set(suite.asm.MNEMONICS))

    def test_branch_outcomes_and_pairs_come_from_the_rows(self):
        program = suite.asm.assemble(
            "LDA A,#0\nJZ x\nNOP\nx: JNZ y\ny: NOP\n")
        cpu = suite.sim.Cpu(program.image)
        seen = coverage.Coverage()
        seen.add(cpu.run(8))
        self.assertEqual(seen.branches["JZ", True], 1)
        self.assertEqual(seen.branches["JNZ", False], 1)
        self.assertEqual(seen.pairs["JZ", "JNZ"], 1)
        self.assertEqual(seen.instructions["NOP"], 1)


class Verdicts(unittest.TestCase):
    def setUp(self):
        self.settings = tool.settings([0, 1])

    def report(self, status="failed", message="seed: cycle 9, field pc",
               rows=10):
        return {"tests": [{"name": tool.test_name(s), "status": status,
                           "error_message": message} for s in (0, 1)],
                "provenance": {"random": {
                    "rows_compared": 2 * rows,
                    "programs": {str(s): {"rows": rows} for s in (0, 1)}}}}

    def test_the_control_needs_a_comparator_report_and_compared_rows(self):
        for seed in (0, 1):
            self.assertGreater(tool.taken_branches(seed), 0)

        def verdict(**kw):
            return self.settings.control_verdict(self.report(**kw))[0]

        self.assertEqual(verdict(), "PASS")
        self.assertEqual(verdict(status="passed"), "FAIL")
        self.assertEqual(verdict(message="UnknownBits"), "FAIL")
        self.assertEqual(verdict(rows=0), "BLOCKED")

    def test_one_seed_cannot_supply_the_rows_of_another(self):
        report = self.report()
        report["tests"][1]["status"] = "passed"
        report["provenance"]["random"]["programs"]["0"]["rows"] = 0
        with mock.patch.object(tool, "taken_branches",
                               lambda seed: int(seed == 0)):
            status, message = self.settings.control_verdict(report)
        self.assertEqual(status, "BLOCKED", message)

    def test_a_subset_is_checked_against_its_recorded_seeds(self):
        hashes = RECORD["provenance"]["rtl_sha256"]
        check = self.settings.compare
        fresh = tool.restrict(RECORD, [0, 1])
        self.assertEqual(fresh["test_count"], 2)
        self.assertEqual(check(RECORD, fresh, hashes)[0], "PASS")
        altered = copy.deepcopy(fresh)
        altered["provenance"]["random"]["programs"]["1"]["sha256"] = "0"
        self.assertEqual(check(RECORD, altered, hashes)[0], "FAIL")
        altered["provenance"]["random"]["programs"]["0"]["rows"] = 0
        self.assertEqual(check(RECORD, altered, hashes)[0], "BLOCKED")


class Runner(unittest.TestCase):
    """tools/random_agreement.py main() with klt replaced by a fake that
    runs the requested seeds unless given a partial result."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.record = Path(tmp.name) / "random.json"
        self.control = Path(tmp.name) / "random-control.json"
        self.table = Path(tmp.name) / "coverage.md"
        self.record.write_bytes(tool.RECORD.read_bytes())
        self.table.write_bytes(tool.TABLE.read_bytes())
        # Every run below is pointed at the copies; the committed files
        # must come through untouched.
        committed = {path: path.read_bytes()
                     for path in (tool.RECORD, tool.CONTROL, tool.TABLE)}

        def untouched():
            for path, before in committed.items():
                self.assertTrue(path.read_bytes() == before,
                                f"{path} was rewritten")
        self.addCleanup(untouched)

    def run_tool(self, *flags, ran=None, omit=()):
        def klt(_klt, _request, _outdir, env):
            selected = randprog.parse_seeds(env["ADDERLESS_SEEDS"])
            seeds = selected if ran is None else ran
            directory = Path(env["ADDERLESS_RANDOM_DIR"])
            if "--control" in flags:
                report = tool.restrict(CONTROL, seeds)
                programs = report.pop("provenance")["random"]["programs"]
                for seed, program in programs.items():
                    path = directory / f"seed_{seed}.json"
                    path.write_text(json.dumps(program))
                return report
            for seed in seeds:
                if seed in omit:
                    continue
                run = RUNS.get(seed) or randprog.generate(seed)
                (directory / f"seed_{seed}.json").write_text(json.dumps(
                    {"sha256": run.digest(), "rows": run.cycles}))
            report = copy.deepcopy(RECORD)
            del report["provenance"]
            report["tests"] = [{"name": tool.test_name(s), "status": "passed"}
                               for s in seeds]
            for key in ("test_count", "passed_count"):
                report[key] = len(seeds)
            return report

        out = io.StringIO()
        with mock.patch.object(tool.smoke, "run_klt", klt), \
                mock.patch.object(tool, "TABLE", self.table), \
                mock.patch.object(tool, "RECORD", self.record), \
                mock.patch.object(tool, "CONTROL", self.control), \
                mock.patch.object(tool.smoke, "tooling",
                                  lambda venv: (Path("klt"), "")), \
                mock.patch.object(tool.smoke, "klt_version", lambda klt:
                                  RECORD["provenance"]["klt_version"]), \
                contextlib.redirect_stdout(out):
            return tool.main(flags), out.getvalue()

    def test_a_subset_does_not_limit_later_control_or_coverage_checks(self):
        code, out = self.run_tool("--seeds", "0")
        self.assertEqual(code, 0, out)
        code, out = self.run_tool("--control", "--write")
        self.assertEqual(code, 0, out)
        self.assertIn("CONTROL_OK", out)
        written = json.loads(self.control.read_text())
        self.assertEqual(written["test_count"], len(tool.ALL_SEEDS))
        self.assertEqual(written["provenance"], CONTROL["provenance"])

        self.table.write_text("stale")
        code, out = self.run_tool()
        self.assertEqual(code, 1, out)
        self.assertIn(f"{self.table} does not reproduce", out)

    def test_each_run_needs_its_own_program_rows(self):
        for omit, expected in (([0], 2), ([], 0), ([0], 2)):
            code, out = self.run_tool("--seeds", "0", omit=omit)
            self.assertEqual(code, expected, out)
            if omit:
                self.assertIn("no trace row was compared", out)

    def test_a_partial_run_leaves_both_files_intact(self):
        before = self.record.read_bytes(), self.table.read_bytes()
        code, out = self.run_tool("--write", ran=[1])
        self.assertEqual(code, 2, out)
        self.assertEqual(
            (self.record.read_bytes(), self.table.read_bytes()), before)

    def test_a_complete_run_installs_the_record_and_the_table(self):
        self.record.write_text("{}")
        self.table.write_text("")
        code, out = self.run_tool("--write")
        self.assertEqual(code, 0, out)
        self.assertIn(f"WROTE {self.record} and {self.table}", out)
        written = json.loads(self.record.read_text(encoding="utf-8"))
        # this suite's request, RTL, claim and per-seed block
        self.assertEqual(written["provenance"], RECORD["provenance"])
        self.assertEqual(written["passed_count"], len(tool.ALL_SEEDS))
        self.assertEqual(self.table.read_bytes(), tool.TABLE.read_bytes())

    def test_a_new_seed_does_not_disable_the_check_of_recorded_ones(self):
        code, out = self.run_tool("--seeds", "0,200")
        self.assertEqual(code, 0, out)
        altered = copy.deepcopy(RECORD)
        altered["provenance"]["random"]["programs"]["0"]["sha256"] = "0"
        self.record.write_text(json.dumps(altered))
        code, out = self.run_tool("--seeds", "0,200")
        self.assertEqual(code, 1, out)

    def test_every_new_seed_needs_a_complete_comparison(self):
        for seeds in ("0,200", "200"):
            code, out = self.run_tool("--seeds", seeds, ran=[0])
            self.assertEqual(code, 2, out)


class RowShift(unittest.TestCase):
    def test_a_wrong_field_in_the_last_row_is_not_a_missing_row(self):
        rows = RESULTS[1].rows[:10]
        wrong = copy.deepcopy(rows)
        wrong[-1]["a"] ^= 1
        verdict = compare.compare(rows, wrong)
        self.assertEqual((verdict.kind, verdict.field, verdict.cycle),
                         ("field", "a", 10), verdict.reason)


if __name__ == "__main__":
    unittest.main()

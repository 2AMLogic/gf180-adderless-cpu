"""Verdict tests of the equivalence proof (issue #109): complete success,
mismatch, missing and unresolved points, tool failure and stale digests.
Hermetic: the committed evidence, fake solver logs and a fake yosys; no
PDK, netlist or engine."""

import contextlib
import copy
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "flow"))
import equiv  # noqa: E402
import flow_equiv  # noqa: E402

PROVED = "SAT proof finished - no model found: SUCCESS!\n"
MODEL = ("SAT proof finished - model found: FAIL!\n"
         "  Signal Name  Dec  Hex  Bin\n  -----  ---  ---  ---\n"
         "  \\clk           0    0    0\n  \\r_st         --   --   10\n")
OBS = [{"name": f"ob_{i}", "category": "output", "point": f"p{i}",
        "assume": ["inv"]} for i in range(3)]
EXPECTED = {"output": 3}


def judge(blocks, expected=EXPECTED, vacuity=True):
    log = "".join(f"@@{n}@@\n{t}" for n, t in blocks.items())
    results, _, _ = equiv.parse_results(log, OBS)
    return equiv.verdict(expected, OBS, results, vacuity)


class Verdict(unittest.TestCase):
    def test_complete_success(self):
        status, reasons, counts = judge({o["name"]: PROVED for o in OBS})
        self.assertEqual((status, reasons), ("PASS", []))
        self.assertEqual(counts["output"]["proved"], 3)

    def test_mismatch(self):
        status, _, counts = judge(
            {"ob_0": PROVED, "ob_1": MODEL, "ob_2": PROVED})
        self.assertEqual((status, counts["output"]["mismatch"]), ("FAIL", 1))
        _, _, examples = equiv.parse_results("@@ob_1@@\n" + MODEL, OBS)
        self.assertEqual(examples["ob_1"], {"clk": "0", "r_st": "10"})

    def test_missing_point(self):
        status, _, counts = judge({o["name"]: PROVED for o in OBS},
                                  {"output": 4})
        self.assertEqual((status, counts["output"]["skipped"]), ("BLOCKED", 1))
        self.assertEqual(judge({o["name"]: PROVED for o in OBS},
                               {"output": 3, "reset": 1})[0], "BLOCKED")

    def test_unresolved_point(self):
        for text in ("", "Interrupted SAT solver: TIMEOUT!\n"):
            status, _, counts = judge(
                {"ob_0": PROVED, "ob_1": text, "ob_2": PROVED})
            self.assertEqual(
                (status, counts["output"]["unresolved"]), ("BLOCKED", 1))

    def test_vacuous_assumptions(self):
        self.assertEqual(judge({o["name"]: PROVED for o in OBS},
                               vacuity=False)[0], "BLOCKED")

    def test_control(self):
        base = {"verdict": "FAIL", "reasons": [], "counts": {
            "output": {"unresolved": 0, "skipped": 0}},
            "failing": [{"result": "mismatch", "counterexample": {}}]}
        self.assertEqual(equiv.control_verdict(base)[0], "PASS")
        for change, want in (({"verdict": "PASS", "failing": []}, "FAIL"),
                             ({"verdict": "BLOCKED", "failing": []},
                              "BLOCKED")):
            self.assertEqual(
                equiv.control_verdict({**base, **change})[0], want)


class Setup(unittest.TestCase):
    def test_tool_failure(self):
        with tempfile.TemporaryDirectory() as tmp:
            fake = Path(tmp, "yosys")
            fake.write_text("#!/bin/sh\necho 'ERROR: boom' >&2\nexit 1\n")
            fake.chmod(0o755)
            with mock.patch.dict(os.environ, {"PATH": tmp}):
                with self.assertRaisesRegex(equiv.Blocked, "exit 1"):
                    equiv.yosys("", Path(tmp), Path(tmp, "a.log"))
            with mock.patch.dict(os.environ, {"PATH": "/nonexistent"}):
                with self.assertRaisesRegex(equiv.Blocked, "did not run"):
                    equiv.yosys("", Path(tmp), Path(tmp, "a.log"))

    def test_runner_without_toolchain_is_blocked(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(flow_equiv.main(["--venv", "/nonexistent"]), 2)

    def test_missing_mapping(self):
        gate = [{"id": "u1", "kind": "ff"}]
        with self.assertRaisesRegex(equiv.Blocked, "missing mapping"):
            equiv.relate(gate, [], {})
        with self.assertRaisesRegex(equiv.Blocked, "missing mapping"):
            equiv.relate(gate, [], {"u1": ("reg", "a[0]")})

    def test_unsupported_cell_model(self):
        cell = f"{equiv.LIB}__latq_1"
        func = f"{equiv.LIB}__latq_func"
        models = (f"module {cell}(E, D, Q);\n {func} i(E, D, Q);\n"
                  f"endmodule\nmodule {func}(E, D, Q);\n"
                  " buf g(Q, D);\nendmodule\n")
        with self.assertRaisesRegex(equiv.Blocked, "unsupported cell"):
            equiv.check_sequential_models(models, [cell])
        with self.assertRaisesRegex(equiv.Blocked, "unsupported cell"):
            equiv.combinational_model(models, f"{equiv.LIB}__absent_1")


class Current(unittest.TestCase):
    """The committed evidence against a copy of the files it names."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        for name in (flow_equiv.EVIDENCE, flow_equiv.HOLD, flow_equiv.MAPPED,
                     flow_equiv.RTL_CORE, *flow_equiv.PROVER):
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(REPO / name, self.root / name)

    def check(self, *extra):
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            code = flow_equiv.main(["--current", "--root", str(self.root),
                                    *extra])
        return code, out.getvalue()

    def edit(self, name, change):
        path = self.root / name
        doc = json.loads(path.read_text())
        change(doc)
        path.write_text(json.dumps(doc))

    def test_current_evidence_passes(self):
        self.assertEqual(self.check()[0], 0)

    def test_netlist_change_is_stale(self):
        self.edit(flow_equiv.HOLD,
                  lambda d: d.update(netlist_sha256="0" * 64))
        code, out = self.check()
        self.assertEqual(code, 1)
        self.assertIn("stale evidence: netlist_sha256", out)

    def test_netlist_file_change_is_stale(self):
        netlist = self.root / "changed.v"
        netlist.write_text("module adderless_core; endmodule\n")
        self.assertEqual(self.check("--netlist", str(netlist))[0], 1)

    def test_rtl_and_prover_changes_are_stale(self):
        for name in (flow_equiv.RTL_CORE, flow_equiv.PROVER[0]):
            original = (self.root / name).read_text()
            (self.root / name).write_text(original + "\n")
            self.assertEqual(self.check()[0], 1, name)
            (self.root / name).write_text(original)

    def test_incomplete_evidence_fails(self):
        original = json.loads((REPO / flow_equiv.EVIDENCE).read_text())
        for change in (
                lambda d: d["product"]["counts"]["output"].update(proved=37),
                lambda d: d["product"]["counts"].pop("reset"),
                lambda d: d["controls"].pop("mutant"),
                lambda d: d.update(verdict="FAIL")):
            doc = copy.deepcopy(original)
            change(doc)
            (self.root / flow_equiv.EVIDENCE).write_text(json.dumps(doc))
            self.assertEqual(self.check()[0], 1)

    def test_unreadable_evidence_is_blocked(self):
        (self.root / flow_equiv.EVIDENCE).write_text("{")
        self.assertEqual(self.check()[0], 2)


if __name__ == "__main__":
    unittest.main()

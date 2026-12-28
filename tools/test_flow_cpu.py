#!/usr/bin/env python3
"""Regression tests for flow/flow_cpu.py and the mapped-state code of
verification/cpu_bench.py.  Stdlib only: no engine, PDK or cocotb."""

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent


def load(name, rel):
    spec = importlib.util.spec_from_file_location(name, REPO / rel)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


flow = load("flow_cpu", "flow/flow_cpu.py")


def load_bench():
    """cpu_bench with its cocotb imports stubbed."""
    stubs = {n: mock.MagicMock() for n in (
        "cocotb", "cocotb.clock", "cocotb.handle", "cocotb.triggers",
        "cocotb.types", "cocotb.utils")}
    stubs["cocotb.types"].LogicArray = type("LogicArray", (str,), {})
    with mock.patch.dict(sys.modules, stubs), \
            mock.patch.object(sys, "path",
                              [str(REPO / "verification"), *sys.path]):
        return load("cpu_bench", "verification/cpu_bench.py")


class Control(unittest.TestCase):
    """The control gate reads the checker's own two-word verdicts: a
    carry of A and one register for every register and sum bit 1 to 7 (issue #84)."""
    GOOD = {"verdict": "two-word carry", "words": ["a", "r5"], "bit": 1,
            "carry_bit": 0, "sources": ["r5[1]", "a[1]", "r5[0]", "a[0]"]}

    @staticmethod
    def signature(bit, carry, words=("a", "r5"), verdict="two-word carry"):
        return {"verdict": verdict, "words": list(words), "bit": bit,
                "carry_bit": carry, "sources": ["x"] * 4}

    def reasons(self, signatures, golden_carries=0):
        rep = {"cells": {}, "carry_signatures": signatures,
               "two_word_carries": sum(s["verdict"] == "two-word carry"
                                       for s in signatures)}
        golden = {"two_word_carries": golden_carries}
        reasons, inserted = flow.control_rejected(rep, golden)
        expected = [s for s in signatures if s.get("words", ["", ""])[0] == "a"
                    and s["words"][1].startswith("r")
                    and s["verdict"] == "two-word carry"
                    and s["carry_bit"] < s["bit"]]
        self.assertEqual(inserted, expected)
        return reasons

    def test_every_sum_bit_of_a_and_every_register_is_required(self):
        full = [self.signature(k, k - 1, ("a", f"r{r}"))
                for r in range(7) for k in range(1, 8)]
        self.assertEqual(self.reasons(full), [])
        for drop in range(len(full)):
            self.assertTrue(self.reasons(full[:drop] + full[drop + 1:]))
        # One register's witnesses do not stand in for the others'.
        self.assertTrue(self.reasons(
            [self.signature(k, k - 1) for k in range(1, 8)]))
        self.assertTrue(self.reasons([self.signature(k, k) for k in
                                      range(1, 8)]))      # carry not below

    def test_unrelated_signatures_do_not_count(self):
        for words in (["r0", "r1"], ["a", "a"], ["a", "ir"], ["a", "pc"]):
            self.assertTrue(self.reasons(
                [self.signature(k, k - 1, words) for k in range(1, 8)]),
                words)
        excluded = [self.signature(k, k - 1, verdict="excluded")
                    for k in range(1, 8)]
        self.assertTrue(self.reasons(excluded))

    def test_adder_cells_fail_the_control(self):
        rep = {"cells": {"gf180mcu_fd_sc_mcu7t5v0__addf_1": 1},
               "carry_signatures": [dict(self.GOOD)],
               "two_word_carries": 1}
        reasons, _ = flow.control_rejected(rep, {"two_word_carries": 0})
        self.assertIn("control netlist carries adder cells", reasons)

    def test_a_golden_core_with_a_carry_is_not_a_control(self):
        reasons = self.reasons([dict(self.GOOD)], golden_carries=1)
        self.assertIn("golden core already carries two-word carries", reasons)


class Sta(unittest.TestCase):
    def report(self):
        path = {"status": "ok", "slack_ns": -1.0, "startpoint": "a",
                "endpoint": "b"}
        return {"status": "ok", "corners": [
            {"corner": c, "worst_slack_ns": -1.0, "worst_setup_path": path,
             "worst_hold_slack_ns": -1.0, "worst_hold_path": path}
            for c in flow.CORNERS]}

    def test_negative_slack_is_a_complete_estimate(self):
        self.assertEqual(flow.sta_gate(self.report()), [])

    def test_missing_estimates(self):
        for change in (lambda r: r.update(corners=[]),
                       lambda r: r["corners"].pop(),
                       lambda r: r["corners"][0].pop("worst_hold_path"),
                       lambda r: r["corners"][0].update(worst_slack_ns=None)):
            report = self.report()
            change(report)
            self.assertTrue(flow.sta_gate(report))


class Evidence(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        patch = mock.patch.multiple(flow, REPO=self.root,
                                    EVID=self.root / "evidence")
        patch.start()
        self.addCleanup(patch.stop)

    def check(self, records, published):
        with contextlib.redirect_stdout(io.StringIO()):
            return flow.check(records, {"sim": "PASS"}, published)

    def test_blocked_record_keeps_the_committed_evidence(self):
        kept = self.root / "evidence" / "cpu-sim.json"
        flow.dump(kept, {"old": True})
        with contextlib.redirect_stdout(io.StringIO()):
            flow.write_evidence({"sim": flow.finish({}, "BLOCKED")})
        self.assertEqual(json.loads(kept.read_text()), {"old": True})
        self.assertTrue((self.root / flow.WORK / "blocked-sim.json").exists())

    def test_published_report_is_checked(self):
        path = self.root / "cpu-mapped.json"
        published = {"sim": (path, {"provenance": {"netlist_sha256": "a"}})}
        self.assertEqual(self.check({}, published), 2)
        flow.dump(path, published["sim"][1])
        self.assertEqual(self.check({}, published), 0)
        flow.dump(path, {"provenance": {"netlist_sha256": "b"}})
        self.assertEqual(self.check({}, published), 1)

    def test_request_identity_ignores_where_the_checkout_is(self):
        def identity(root):
            pdk = self.root / "pdk"
            with mock.patch.object(flow, "REPO", root):
                req = flow.fv_request(
                    root / "flow/build/sim/request.json",
                    root / "flow/build/sim/n.v",
                    root / "flow/build/sim/map.json", pdk, root)
                return flow.request_identity(req, pdk)
        self.assertEqual(identity(self.root / "one"),
                         identity(self.root / "deeper/two"))


class Handle:
    def __init__(self, value):
        self.value = value


class MappedState(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.bench = load_bench()

    def mapped(self, values, state):
        flops = [{"inst": f"f{i}", "q_pin": "Q", "d_pin": "D"}
                 for i in range(len(values))]
        core = {f"f{i}": {"Q": Handle(v)} for i, v in enumerate(values)}
        bench = object.__new__(self.bench.Bench)
        bench.core, bench.pending = core, {}
        bench._map_registers({"flops": flops, "registers": {}, "stack": [],
                              "state": state})
        return bench

    def test_binary_state_register(self):
        bench = self.mapped("0100", {"bits": [0, 1, 2, 3], "one_hot": False})
        self.assertEqual(bench.state(), 2)

    def test_one_hot_state_register(self):
        bench = self.mapped("010", {"bits": {"2": 0, "0": 2, "1": 1},
                                    "one_hot": True})
        self.assertEqual(bench.state(), 1)

    def test_read_with_a_write_pending(self):
        bench = self.mapped("10", {"bits": [], "one_hot": False})
        reg = self.bench.Reg(bench, [0, 1])
        bench.pending[1] = "1"
        with mock.patch.object(self.bench, "LogicArray", str):
            self.assertEqual(reg.value, "11")

    def test_one_hot_state_flops_are_mapped(self):
        smap = {"flops": [{"inst": "f", "d_pin": "D"}], "registers": {},
                "stack": [], "state": {"bits": {3: 0}, "one_hot": True}}
        self.assertEqual(flow.register_pins(smap), {"f.D": "state[3]"})


if __name__ == "__main__":
    unittest.main()

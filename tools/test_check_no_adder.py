#!/usr/bin/env python3
"""Tests for tools/check_no_adder.py (issue #67).

Hermetic: committed netlists, elaborated designs and cell functions under
tools/no_adder/.  No PDK, Yosys or klt.  Stdlib only.
"""

import importlib.util
import json
import re
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

TOOLS = Path(__file__).resolve().parent
DATA = TOOLS / "no_adder"
CHECKER = TOOLS / "check_no_adder.py"

spec = importlib.util.spec_from_file_location("check_no_adder", CHECKER)
na = importlib.util.module_from_spec(spec)
spec.loader.exec_module(na)

CELLS = json.loads((DATA / "cells.json").read_text())["cells"]
LIB = "gf180mcu_fd_sc_mcu7t5v0__"
PASSING = ["incrementer", "decrementer", "comparator", "muxed_ops"]
TWO_WORD = ["ripple_adder", "subtractor", "cla_adder", "borrow_only",
            "mux_adder"]


def netlist(name):
    return (DATA / "netlists" / f"{name}.v").read_text()


def elaborated(name):
    return json.loads((DATA / "elaborated" / f"{name}.json").read_text())


def check(text, cells=CELLS):
    return na.check_mapped(text, cells)


def small(body, inputs="a, b, c", outputs="y"):
    """A netlist around hand-written instances."""
    names = f"{inputs}, {outputs}"
    return (f"module t({names});\n input {inputs};\n output {outputs};\n"
            f"{body}\nendmodule\n")


def rename(text):
    """Give every net, instance, port and module a meaningless name."""
    keywords = {"module", "endmodule", "input", "output", "wire", "assign"}
    table, out, previous = {}, [], None
    for match in na.TOKEN_RE.finditer(text):
        tok = match.group("tok")
        if tok is None:
            out.append(" ")
            continue
        is_name = tok[0] == "\\" or tok[0].isalpha() or tok[0] == "_"
        if is_name and tok not in keywords and previous != "." \
                and not tok.startswith("gf180mcu_"):
            out.append(table.setdefault(tok, f"zz{len(table)}q"))
        else:
            out.append(tok)
        previous = tok
    return "".join(out), table


def shape(result):
    failures, inventory = result
    return (bool(failures), len(failures),
            Counter(c["class"] for c in inventory["cones"]),
            sorted((w["step"], len(w["bits_lsb_first"]))
                   for w in inventory["step_words"]))


class Passing(unittest.TestCase):
    def test_permitted_circuits_pass_both_checks(self):
        for name in PASSING:
            with self.subTest(name):
                self.assertEqual(check(netlist(name))[0], [])
                self.assertEqual(
                    na.check_elaborated(elaborated(name))[0], [])

    def test_incrementer_inventory_names_the_step(self):
        inventory = check(netlist("incrementer"))[1]
        self.assertEqual(inventory["step_words"], [
            {"step": "+1",
             "bits_lsb_first": [f"q[{i}]" for i in range(8)]}])
        self.assertIn("step(+1)", {c["class"] for c in inventory["cones"]})

    def test_decrementer_inventory_names_the_step(self):
        inventory = check(netlist("decrementer"))[1]
        self.assertEqual(inventory["step_words"], [
            {"step": "-1",
             "bits_lsb_first": [f"a[{i}]" for i in range(8)]}])

    def test_bit_order_comes_from_the_functions_not_the_suffixes(self):
        order = [5, 2, 7, 0, 3, 6, 1, 4]
        text = re.sub(r"\ba\[(\d)\](?!:)",
                      lambda m: f"a[{order[int(m.group(1))]}]",
                      netlist("decrementer"))
        text = text.replace(f"input [{order[7]}]", "input [7:0]")
        words = check(text)[1]["step_words"]
        self.assertEqual(words[0]["bits_lsb_first"],
                         [f"a[{i}]" for i in order])

    def test_comparator_words_and_order(self):
        cones = {c["output"]: c
                 for c in check(netlist("comparator"))[1]["cones"]}
        lt = cones["output lt"]
        self.assertEqual(lt["class"], "comparator")
        # lt = a < b: the pairs run msb first, the word that wins is b.
        self.assertEqual(lt["pairs_msb_first"],
                         [[f"b[{i}]", f"a[{i}]"] for i in range(7, -1, -1)])
        self.assertEqual(cones["output eq"]["pair_kinds"], ["equality"] * 8)


class NegativeControls(unittest.TestCase):
    def test_two_word_networks_fail_without_adder_cells(self):
        for name in TWO_WORD:
            with self.subTest(name):
                failures, inventory = check(netlist(name))
                self.assertFalse(
                    [c for c in inventory["cells"]
                     if na.ADDER_CELL_RE.search(c)])
                self.assertTrue(
                    [f for f in failures if f.startswith("two-word carry")])
                self.assertTrue(
                    [f for f in failures if f.startswith("unclassified")])

    def test_every_adder_cell_drive_strength_fails(self):
        clean = netlist("comparator")
        names = [f"{lib}__{kind}_{size}"
                 for lib in ("gf180mcu_fd_sc_mcu7t5v0",
                             "gf180mcu_fd_sc_mcu9t5v0")
                 for kind in ("addf", "addh") for size in (1, 2, 4)]
        for cell in names:
            with self.subTest(cell):
                pins = ".A(a[0]), .B(b[0]), .S(), .CO()"
                if "addf" in cell:
                    pins += ", .CI(a[1])"
                text = clean.replace("endmodule",
                                     f"  {cell} extra ({pins});\nendmodule")
                failures = check(text)[0]
                self.assertIn(f"adder cell {cell} (instance extra)", failures)

    def test_unknown_cell_fails(self):
        failures = check(small(
            "  mystery u (.A(a), .Z(y));"))[0]
        self.assertIn("cell with no known function: mystery (instance u)",
                      failures)

    def test_library_cell_without_a_function_fails(self):
        cells = dict(CELLS)
        del cells[LIB + "xor2_1"]
        text = small(f"  {LIB}xor2_1 u (.A1(a), .A2(b), .Z(y));")
        self.assertTrue(check(text, cells)[0])

    def test_latch_breaks_the_cone_and_checks_its_inputs(self):
        failures, inventory = check(small(
            f"  {LIB}latq_1 u (.D(a), .E(b), .Q(y));"))
        self.assertEqual(failures, [])
        cones = {c["output"]: c for c in inventory["cones"]}
        self.assertEqual(cones["output y"]["sources"], ["y"])
        self.assertEqual(cones["u.D"]["sources"], ["a"])
        self.assertEqual(cones["u.E"]["sources"], ["b"])

    def two_bit_latch_adder(self, carry_enable):
        return small(
            "  wire p, q, g;\n"
            f"  {LIB}xor2_1 x0 (.A1(a0), .A2(b0), .Z(s0));\n"
            f"  {LIB}xor2_1 x1 (.A1(a1), .A2(b1), .Z(p));\n"
            f"  {LIB}latq_1 l (.D(p), .E(en), .Q(q));\n"
            f"  {LIB}and2_1 n (.A1(a0), .A2(b0), .Z(g));\n"
            + (f"  wire h;\n  {LIB}latq_1 m (.D(g), .E({carry_enable}), .Q(h));\n"
               if carry_enable else "")
            + f"  {LIB}xor2_1 x2 (.A1(q), .A2({'h' if carry_enable else 'g'}), "
            ".Z(s1));",
            inputs="a0, a1, b0, b1, en, en2", outputs="s0, s1")

    def test_adder_through_a_transparent_latch_is_caught(self):
        for enable in (None, "en"):
            with self.subTest(enable):
                failures, inventory = check(self.two_bit_latch_adder(enable))
                self.assertTrue([f for f in failures
                                 if f.startswith("transparent latches:")
                                 and "carry" in f], failures)
                self.assertTrue(
                    inventory["transparent_latches"]["carry_signatures"])

    def test_latches_on_different_enables_are_incomplete(self):
        failures, inventory = check(self.two_bit_latch_adder("en2"))
        self.assertTrue([f for f in failures if "different enables" in f])
        self.assertIn("latch transparency",
                      [i["check"] for i in inventory["incomplete"]])

    def test_parity_and_majority_are_unclassified(self):
        xor3 = small(f"  {LIB}xor3_1 u (.A1(a), .A2(b), .A3(c), .Z(y));")
        majority = small(
            "  wire n;\n"
            f"  {LIB}aoi222_1 u (.A1(a), .A2(b), .B1(b), .B2(c), "
            ".C1(a), .C2(c), .ZN(n));\n"
            f"  {LIB}inv_1 v (.I(n), .ZN(y));")
        for text in (xor3, majority):
            self.assertEqual(check(text)[0],
                             ["unclassified cone: output y"])

    def test_broken_netlists_fail(self):
        inv = f"  {LIB}inv_1 "
        for body, word in (
                ("", "undriven"),
                (f"{inv}u (.I(a), .ZN(y));\n{inv}v (.I(b), .ZN(y));",
                 "multiply driven"),
                (f"  wire n;\n{inv}u (.I(y), .ZN(n));\n"
                 f"{inv}v (.I(n), .ZN(y));", "loop"),
                (f"{inv}u (.ZN(y));", "bad pin")):
            with self.subTest(word):
                self.assertTrue(
                    [f for f in check(small(body))[0] if word in f])

    def test_search_budget_exhaustion_fails(self):
        saved, na.MUX_BUDGET = na.MUX_BUDGET, 1
        try:
            self.assertTrue(check(netlist("muxed_ops"))[0])
        finally:
            na.MUX_BUDGET = saved

    def test_wide_cone_search_that_split_a_witness_is_not_a_pass(self):
        # sum = x ^ y ^ AND(z[22:0]) is a sum bit under z[22:2] high; x
        # fans out most, so the restriction search splits it first.
        body, level = [], [f"z[{i}]" for i in range(23)]
        wire, bx = 0, "x"
        for i in range(8):
            body.append(f"  wire b{i};\n  {LIB}buf_1 b{i}_u "
                        f"(.I({bx}), .Z(b{i}));")
            bx = f"b{i}"
        while len(level) > 1:
            above = []
            for i in range(0, len(level) - 1, 2):
                body.append(f"  wire a{wire};\n  {LIB}and2_1 a{wire}_u "
                            f"(.A1({level[i]}), .A2({level[i + 1]}), "
                            f".Z(a{wire}));")
                above.append(f"a{wire}")
                wire += 1
            level = above + level[len(level) & ~1:]
        body += [f"  wire s;\n  {LIB}xor3_1 s_u (.A1({bx}), .A2(y), "
                 f".A3({level[0]}), .Z(s));",
                 f"  {LIB}xor2_1 o_u (.A1(s), .A2(x), .Z(out));"]
        text = ("module t(x, y, z, out);\n input x, y;\n input [22:0] z;\n"
                " output out;\n" + "\n".join(body) + "\nendmodule\n")
        failures, inventory = check(text)
        self.assertTrue(failures)
        self.assertIn("s", [i.get("net") for i in inventory["incomplete"]]
                      + [c["net"] for c in inventory["carry_signatures"]])

    def test_isolated_feedback_loop_fails(self):
        inv = f"  {LIB}inv_1 "
        failures = check(small(
            f"  wire m, n;\n{inv}u (.I(m), .ZN(n));\n{inv}v (.I(n), .ZN(m));"
            "\n  assign y = a;"))[0]
        self.assertTrue([f for f in failures if "loop" in f], failures)

    def test_cone_build_budget_exhaustion_is_reported(self):
        saved, na.NODE_BUDGET = na.NODE_BUDGET, 3
        try:
            failures, inventory = check(netlist("ripple_adder"))
        finally:
            na.NODE_BUDGET = saved
        self.assertTrue(failures)
        self.assertIn("cone build",
                      [i["check"] for i in inventory["incomplete"]])

    def test_documented_limit_pruned_borrow_is_the_comparator(self):
        # A subtractor keeping only its borrow, with the difference logic
        # optimised away, computes a < b and nothing else.  The mapped
        # check cannot tell it from CMP; this records that it does not.
        failures, inventory = check(netlist("borrow_only_pruned"))
        self.assertEqual(failures, [])
        cones = {c["output"]: c["class"] for c in inventory["cones"]}
        self.assertEqual(cones["output borrow"], "comparator")


class Flattening(unittest.TestCase):
    def test_adder_spread_over_submodules_is_found(self):
        half = (
            "module bit_(a, b, ci, s, co);\n input a, b, ci;\n"
            " output s, co;\n wire p, g, h;\n"
            f"  {LIB}xor2_1 x (.A1(a), .A2(b), .Z(p));\n"
            f"  {LIB}xor2_1 y (.A1(p), .A2(ci), .Z(s));\n"
            f"  {LIB}and2_1 u (.A1(a), .A2(b), .Z(g));\n"
            f"  {LIB}and2_1 v (.A1(p), .A2(ci), .Z(h));\n"
            f"  {LIB}or2_1 w (.A1(g), .A2(h), .Z(co));\nendmodule\n")
        top = (
            "module t(a, b, s);\n input [1:0] a;\n input [1:0] b;\n"
            " output [1:0] s;\n wire c;\n"
            "  bit_ lo (.a(a[0]), .b(b[0]), .ci(1'h0), .s(s[0]), .co(c));\n"
            "  bit_ hi (.a(a[1]), .b(b[1]), .ci(c), .s(s[1]), .co());\n"
            "endmodule\n")
        failures = check(half + top)[0]
        self.assertIn("unclassified cone: output s[1]", failures)
        self.assertTrue([f for f in failures if "two-word carry" in f])

    def test_unused_logic_behind_an_alias_is_inventoried(self):
        text = small(
            "  wire n;\n  wire dead;\n  assign dead = n;\n"
            f"  {LIB}xor3_1 u (.A1(a), .A2(b), .A3(c), .Z(n));\n"
            "  assign y = a;")
        self.assertEqual(check(text)[0],
                         ["unclassified cone: unused gate output n"])


class Renaming(unittest.TestCase):
    def test_renaming_everything_changes_no_verdict(self):
        for path in sorted((DATA / "netlists").glob("*.v")):
            with self.subTest(path.stem):
                text = path.read_text()
                renamed, table = rename(text)
                self.assertGreater(len(table), 2)
                self.assertEqual(shape(check(renamed)), shape(check(text)))


class PreMapping(unittest.TestCase):
    def test_word_arithmetic_fails(self):
        for name, cell in (("word_add", "$add"), ("word_sub", "$sub")):
            failures = na.check_elaborated(elaborated(name))[0]
            self.assertIn(f"elaborated cell {cell} ", failures[0])

    def test_other_arithmetic_and_unknown_cells_fail(self):
        for cell in ("$alu", "$fa", "$lcu", "$macc_v2", "$mul", "$neg",
                     "$lt", "$something_new", "blackbox"):
            design = {"modules": {"t": {"cells": {"u": {"type": cell}}}}}
            with self.subTest(cell):
                self.assertTrue(na.check_elaborated(design)[0])


class CommandLine(unittest.TestCase):
    def run_cli(self, net, *extra):
        with tempfile.TemporaryDirectory() as tmp:
            out = Path(tmp) / "inventory.json"
            done = subprocess.run(
                [sys.executable, "-I", str(CHECKER), "--netlist", str(net),
                 "--out", str(out), *extra], capture_output=True, text=True)
            report = json.loads(out.read_text()) if out.exists() else None
        return done.returncode, report

    def paths(self, name):
        return (DATA / "netlists" / f"{name}.v",
                "--elaborated", str(DATA / "elaborated" / f"{name}.json"))

    def test_pass_writes_inventory_and_verdict(self):
        status, report = self.run_cli(*self.paths("incrementer"))
        self.assertEqual((status, report["verdict"]), (0, "pass"))
        self.assertTrue(report["cones"])
        self.assertEqual(set(report["inputs"]),
                         {"netlist", "elaborated", "cells"})

    def test_fail_writes_inventory_and_verdict(self):
        status, report = self.run_cli(*self.paths("ripple_adder"))
        self.assertEqual((status, report["verdict"]), (1, "fail"))
        self.assertTrue(report["cones"])

    def test_mapped_only_is_recorded(self):
        status, report = self.run_cli(
            DATA / "netlists" / "comparator.v", "--mapped-only")
        self.assertEqual((status, report["premapping"]), (0, "not run"))

    def test_unreadable_input_is_not_a_pass(self):
        status, report = self.run_cli(DATA / "absent.v", "--mapped-only")
        self.assertEqual((status, report["verdict"]), (2, "fail"))


if __name__ == "__main__":
    unittest.main()

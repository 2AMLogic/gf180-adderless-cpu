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
from unittest.mock import patch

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
            "mux_adder", "carry_select", "subtract_complement",
            "shifted_adder", "decoder_adder"]


def netlist(name):
    return (DATA / "netlists" / f"{name}.v").read_text()


def elaborated(name):
    return json.loads((DATA / "elaborated" / f"{name}.json").read_text())


def check(text, cells=CELLS, words=None):
    return na.check_mapped(text, cells, None, words)


def words_of(name, control=()):
    """The words of a committed circuit, from its elaborated design."""
    return na.Words(elaborated(name), None, control)


def design_of(**widths):
    """An elaborated design of nothing but named words."""
    return {"modules": {"t": {"netnames": {
        n: {"bits": [f"{n}{i}" for i in range(w)]}
        for n, w in widths.items()}}}}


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
    def test_collection_preserves_classification_and_verdict(self):
        text = netlist("cla_adder")
        expected = check(text)
        # Collect at the reported threshold and at every memo miss.
        for threshold in (400, 0):
            with self.subTest(threshold=threshold), \
                    patch.object(na, "GC_AT", threshold):
                self.assertEqual(check(text), expected)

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

    def test_buffered_copies_of_one_latch_enable_are_one_enable(self):
        # a clock-tree-buffered enable is the same enable; an inverted one
        # is not
        for cell, pin, same in (("buf_4", "Z", True), ("inv_1", "ZN", False)):
            with self.subTest(cell):
                text = self.two_bit_latch_adder("en2").replace(
                    "  wire h;\n",
                    f"  wire h, en2;\n  {LIB}{cell} eb (.I(en), .{pin}(en2));\n"
                ).replace("en, en2;", "en;").replace(", en2)", ")")
                failures, _ = check(text)
                self.assertEqual(
                    not [f for f in failures if "different enables" in f], same,
                    failures)
                self.assertTrue([f for f in failures if "carry" in f], failures)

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


class TwoWordRule(unittest.TestCase):
    """DR-0001 rule 3 as the checker states it: a carry signature is a
    two-word carry only when its operands are two bits of two data words
    and its carry is the same lower bit of both (issue #84)."""

    def two_word(self, inventory):
        return [c for c in inventory["carry_signatures"]
                if c["verdict"] == "two-word carry"]

    def test_new_controls_are_rejected_with_every_sum_bit(self):
        # carry-select, subtract by complement, a shifted operand and an
        # operand that passes through a decoder: no addf/addh cell, and
        # a two-word carry of a and b for every carry-dependent sum bit.
        for name, first in (("carry_select", 1), ("subtract_complement", 1),
                            ("shifted_adder", 2), ("decoder_adder", 1)):
            with self.subTest(name):
                failures, inventory = check(
                    netlist(name), words=words_of(name))
                self.assertFalse([c for c in inventory["cells"]
                                  if na.ADDER_CELL_RE.search(c)])
                self.assertEqual(inventory["incomplete"] and
                                 [i for i in inventory["incomplete"]
                                  if i["check"] == "two-word carry"], [])
                found = {c["bit"] for c in self.two_word(inventory)
                         if sorted(c["words"]) == ["a", "b"]}
                self.assertEqual(found, set(range(first, 8)))
                self.assertTrue([f for f in failures
                                 if f.startswith("two-word carry")])

    def test_shifted_operand_matches_bits_through_one_shift(self):
        # a + (b << 1): sum bit k XORs a[k] with b[k-1]; its carry is
        # a[k-1] and b[k-2] or lower, never a[k] with b[k].
        inventory = check(netlist("shifted_adder"),
                          words=words_of("shifted_adder"))[1]
        for c in self.two_word(inventory):
            x, y, u, v = [re.fullmatch(r"(\w)\[(\d)\]", s).groups()
                          for s in c["sources"]]
            self.assertEqual((int(x[1]), int(y[1])),
                             (c["bit"], c["bit"] - 1))
            self.assertLess(int(u[1]), c["bit"])
            self.assertLess(int(v[1]), c["bit"] - 1)
            self.assertLess(c["carry_bit"], c["bit"])

    def test_decoder_parity_is_set_aside_and_listed_with_its_reason(self):
        # The same function as a sum bit, on opcode bits: no failure, and
        # every signature the rule set aside is in the record with why.
        for control, reasons in (((), {"operands are two bits of one word"}),
                                 (("op",), {"operands are two bits of one word",
                                            "operand op[5] is a control bit of op"})):
            with self.subTest(control):
                failures, inventory = check(
                    netlist("decode_parity"), words=words_of("decode_parity",
                                                             control))
                # A parity-shaped cone is in no class; that strictness is
                # the checker's, and is not what the rule decides.
                self.assertEqual([f for f in failures
                                  if not f.startswith("unclassified")], [])
                self.assertEqual({c["reason"] for c in
                                  inventory["carry_signatures"]}, reasons)
                self.assertEqual(inventory["excluded_signatures"], 2)
                self.assertEqual(inventory["two_word_carries"], 0)
                for c in inventory["carry_signatures"]:
                    self.assertEqual(c["verdict"], "excluded")

    def test_without_the_rule_the_decoder_parity_fails(self):
        failures, inventory = check(netlist("decode_parity"))
        self.assertEqual(len(self.two_word(inventory)), 2)
        self.assertEqual(len([f for f in failures
                              if f.startswith("two-word")]), 2)
        self.assertEqual(inventory["excluded_signatures"], 0)

    def test_first_witness_set_aside_a_qualifying_one_still_rejects(self):
        # y = (a[5] ^ a[0] ^ (a[1] & a[2])) ^ (a[1] ^ b[1] ^ (a[0] & b[0])].
        # Walked from y, the decoder's sources are numbered first, so the
        # first witness is its parity (two bits of a); the adder's bit 1
        # is behind it.
        text = ("module t(a, b, y);\n input [7:0] a;\n input [7:0] b;\n"
                " output y;\n  wire d, s, n1, n2;\n"
                f"  {LIB}and2_1 u1 (.A1(a[1]), .A2(a[2]), .Z(n1));\n"
                f"  {LIB}xor3_1 u2 (.A1(a[5]), .A2(a[0]), .A3(n1), .Z(d));\n"
                f"  {LIB}and2_1 u3 (.A1(a[0]), .A2(b[0]), .Z(n2));\n"
                f"  {LIB}xor3_1 u4 (.A1(a[1]), .A2(b[1]), .A3(n2), .Z(s));\n"
                f"  {LIB}xor2_1 u5 (.A1(d), .A2(s), .Z(y));\nendmodule\n")
        words = na.Words(design_of(a=8, b=8))
        failures, inventory = check(text, words=words)
        by_source = {tuple(c["sources"]): c
                     for c in inventory["carry_signatures"]
                     if c["gate"] == "u5"}
        # Both dispositions are recorded at the gate that has both.
        parity = by_source[("a[5]", "a[0]", "a[1]", "a[2]")]
        self.assertEqual((parity["verdict"], parity["reason"]),
                         ("excluded", "operands are two bits of one word"))
        adder = by_source[("a[1]", "b[1]", "a[0]", "b[0]")]
        self.assertEqual((adder["verdict"], adder["bit"], adder["carry_bit"]),
                         ("two-word carry", 1, 0))
        self.assertIn("two-word carry at y (gate u5): a[1] ^ b[1] ^ "
                      "(a[0] & b[0])", failures)
        self.assertEqual(adder["gate"], "u5")

    # Two registers and s = a + b modulo four, the high sum bit routed to
    # two enables; q names the nets the flip-flops drive (a0 a1 b0 b1).
    @staticmethod
    def registered_adder(q, extra=""):
        flops = "".join(
            f"  {LIB}dffq_1 f{i} (.D(d[{i}]), .CLK(clk), .Q({net}));\n"
            for i, net in enumerate(q))
        a0, a1, b0, b1 = q
        wires = "".join(f" wire {n};\n" for n in q if n.startswith("_"))
        if a0.startswith("pair"):
            wires += " wire [3:0] pair;\n wire [1:0] a, b;\n"
        elif b0.startswith("b"):
            wires += " wire [1:0] a, b;\n"
        return (f"module t(clk, d, s0, lo, hi);\n input clk;\n"
                f" input [3:0] d;\n output s0, lo, hi;\n{wires}{extra}"
                f" wire n, s1, na;\n{flops}"
                f"  {LIB}xor2_1 g0 (.A1({a0}), .A2({b0}), .Z(s0));\n"
                f"  {LIB}and2_1 g1 (.A1({a0}), .A2({b0}), .Z(n));\n"
                f"  {LIB}xor3_1 g2 (.A1({a1}), .A2({b1}), .A3(n), .Z(s1));\n"
                f"  {LIB}inv_1 g3 (.I({a1}), .ZN(na));\n"
                f"  {LIB}and2_1 g4 (.A1(s1), .A2(na), .Z(lo));\n"
                f"  {LIB}and2_1 g5 (.A1(s1), .A2({a1}), .Z(hi));\nendmodule\n")

    def assert_adder_at_s1(self, text, words):
        failures, inventory = check(text, words=words)
        self.assertIn("g2", [c["gate"] for c in self.two_word(inventory)])
        self.assertTrue([f for f in failures
                         if f.startswith("two-word carry")])

    def test_an_alias_does_not_change_the_verdict(self):
        words = na.Words(design_of(a=2, b=2))
        direct = ["a[0]", "a[1]", "b[0]", "b[1]"]
        self.assert_adder_at_s1(self.registered_adder(direct), words)
        for i, name in enumerate(direct):
            with self.subTest(name):
                q = direct[:i] + ["_q_"] + direct[i + 1:]
                self.assert_adder_at_s1(self.registered_adder(
                    q, f" assign {name} = _q_;\n"), words)
                # With no alias at all the source is unresolved; it stays
                # in the search.
                self.assert_adder_at_s1(self.registered_adder(q), words)

    def test_operands_packed_into_one_vector_are_still_two_words(self):
        design = {"modules": {"t": {"netnames": {
            "pair": {"bits": [1, 2, 3, 4]}, "a": {"bits": [1, 2]},
            "b": {"bits": [3, 4]}}}}}
        packed = ["pair[0]", "pair[1]", "pair[2]", "pair[3]"]
        for label, extra in (("elaborated views", ""),
                             ("netlist aliases", " assign a = pair[1:0];\n"
                              " assign b = pair[3:2];\n")):
            with self.subTest(label):
                self.assert_adder_at_s1(
                    self.registered_adder(packed, extra), na.Words(design))

    def test_a_wider_view_of_one_word_does_not_make_two_words(self):
        # `t` holds every bit of `op`, as a branch target holds the
        # instruction byte: two op bits are still bits of one word.
        design = {"modules": {"t": {"netnames": {
            "op": {"bits": [1, 2, 3, 4]},
            "t": {"bits": [1, 2, 3, 4, 5]}}}}}
        words = na.Words(design)
        names = ["op[3]", "op[1]", "op[0]", "op[2]"]
        info = {i: words.look(n) for i, n in enumerate(names)}
        carry, reason, _ = na.judge((0, 1, 2, 3), info, names)
        self.assertEqual((carry, reason),
                         (False, "operands are two bits of one word"))

    def test_a_source_of_no_known_word_is_not_excused(self):
        # The rule reads words from the elaborated design.  A design that
        # does not name b leaves b's bits unknown, and they excuse nothing.
        hidden = json.loads(json.dumps(elaborated("ripple_adder"))
                            .replace('"b"', '"zz"'))
        for label, design in (("unnamed", design_of(a=8)),
                              ("renamed", hidden)):
            with self.subTest(label):
                failures, inventory = check(
                    netlist("ripple_adder"), words=na.Words(design))
                found = self.two_word(inventory)
                self.assertGreaterEqual(len(found), 7)
                self.assertTrue(all(c["reason"] and "not a bit of any "
                                    "elaborated word" in c["reason"]
                                    for c in found))
                self.assertEqual(inventory["excluded_signatures"], 0)
                self.assertTrue([f for f in failures
                                 if f.startswith("two-word carry")])
                self.assertTrue([f for f in failures
                                 if f.startswith("two-word carry")])

    def test_renamed_adder_with_the_original_words_is_still_rejected(self):
        text, _ = rename(netlist("ripple_adder"))
        failures, inventory = check(text, words=words_of("ripple_adder"))
        self.assertGreaterEqual(len(self.two_word(inventory)), 7)

    def test_control_field_keeps_address_bits_in_the_carry_search(self):
        words = na.Words(design_of(ir=8, a=8), control=["ir[7:3]"])
        self.assertEqual(words.describe()["control_fields"], ["ir[7:3]"])
        for bit in (2, 3, 7):
            names = [f"ir[{bit}]", f"a[{bit}]", "ir[0]", "a[0]"]
            info = {i: words.look(name) for i, name in enumerate(names)}
            carry, _, _ = na.judge((0, 1, 2, 3), info, names)
            self.assertEqual(carry, bit == 2)
        with self.assertRaises(na.CheckError):
            na.Words(design_of(ir=8), control=["ir[8:3]"])

    def test_the_words_are_recorded(self):
        inventory = check(netlist("decode_parity"),
                          words=words_of("decode_parity", ("op",)))[1]
        self.assertEqual(inventory["words"]["control_words"], ["op"])
        self.assertEqual(inventory["words"]["words"]["op"],
                         {"width": 8, "role": "control"})
        self.assertEqual(inventory["words"]["words"]["a"],
                         {"width": 8, "role": "data"})
        self.assertIsNone(check(netlist("decode_parity"))[1]["words"])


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

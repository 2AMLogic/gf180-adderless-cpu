#!/usr/bin/env python3
"""Regression tests for flow/flow_cpu.py and the mapped-state code of
verification/cpu_bench.py.  Stdlib only: no engine, PDK or cocotb."""

import contextlib
import importlib.util
import io
import json
import re
import shutil
import subprocess
import sys
import tempfile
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

from agreement import suite
from agreement.control import MUST_FAIL, missed_named_tests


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


class RunnerCLI(unittest.TestCase):
    def test_help_with_isolated_python(self):
        result = subprocess.run(
            [sys.executable, "-I", "-B", "flow/flow_cpu.py", "--help"],
            cwd=REPO, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("--venv", result.stdout)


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


class SelectTiming(unittest.TestCase):
    timing = load("select_timing", "flow/select_timing.py")
    result = "SELECT_TIMING_RESULT cases=72 windows=136 violations=0\n"

    MODELS = """`timescale 1ns/1ps
module cell_a(A, B, Z);
  input A, B;
  output Z;
  buf (Z, A);
  specify
    if(B===1'b1)
    // comb arc A --> Z
     (A => Z) = (1.0,1.0);
    if(B===1'b0)
     (A => Z) = (1.0,1.0);
    ifnone
    // comb arc A --> Z
     (A => Z) = (1.0,1.0);
  endspecify
endmodule
"""

    NETLIST = """module adderless_core(a, z);
 input a;
 output z;
 wire b;
 lib__tieh tie (.Z(b));
 cell_a u (.A(a), .B(b), .Z(z));
endmodule
"""

    def models_and_instances(self):
        models, arcs, _ = self.timing.unconditional_models(self.MODELS)
        return models, self.timing.mapped_instances(self.NETLIST, arcs, "lib")

    @staticmethod
    def sdf_with_paths(kind, paths, wire="0.00000"):
        return (
            '(DELAYFILE\n (SDFVERSION "3.0")\n (TIMESCALE 1ns)\n'
            ' (CELL\n  (CELLTYPE "adderless_core")\n  (INSTANCE)\n'
            '  (DELAY\n   (ABSOLUTE\n'
            f'    (INTERCONNECT a u/A ({wire}::{wire}))\n'
            '   )\n  )\n )\n'
            f' (CELL\n  (CELLTYPE "{kind}")\n  (INSTANCE u)\n'
            f'  (DELAY\n   (ABSOLUTE\n{paths}'
            '   )\n  )\n'
            '  (TIMINGCHECK\n'
            '    (HOLD (COND EN === 1\'b1 (posedge A)) (posedge B) (0.1::0.1))\n'
            '  )\n )\n)\n')

    def sdf(self, conditional, wire="0.00000"):
        paths = (
            "    (IOPATH A Z (0.60000::0.50000) (0.55000::0.40000))\n"
            "    (COND B===1'b1\n"
            f"     (IOPATH A Z ({conditional}::{conditional}) (0.30000::0.20000)))\n"
            "    (COND B===1'b0\n"
            "     (IOPATH A Z (0.55000::0.55000)))\n")
        return self.sdf_with_paths("cell_a", paths, wire)

    def test_conditional_arcs_join_one_envelope_per_pin_pair(self):
        models, instances = self.models_and_instances()
        self.assertNotIn("if", models.replace("specify", "").replace("endif", ""))
        normalized, merged = self.timing.cell_only_sdf(self.sdf("0.90000"), instances)
        self.assertEqual(merged, 2)
        self.assertNotIn("(COND B", normalized)
        self.assertIn("(IOPATH A Z (0.50000::0.90000) (0.20000::0.55000))",
                      normalized)
        with self.assertRaisesRegex(ValueError, "expected zero-delay"):
            self.timing.cell_only_sdf(self.sdf("0.9", "0.10000"), instances)

    def test_missing_mapped_instance_blocks_even_if_other_instances_match(self):
        _, arcs, _ = self.timing.unconditional_models(self.MODELS)
        netlist = self.NETLIST.replace("endmodule", "cell_a v (.A(a), .B(b)); endmodule")
        instances = self.timing.mapped_instances(netlist, arcs, "lib")
        with self.assertRaisesRegex(ValueError, r"missing SDF instance v \(cell_a\)"):
            self.timing.cell_only_sdf(self.sdf("0.9"), instances)

    def test_only_known_constant_ties_can_lack_model_paths(self):
        _, arcs, _ = self.timing.unconditional_models(self.MODELS)
        with self.assertRaisesRegex(ValueError, r"no model paths for tie \(buffer\)"):
            self.timing.mapped_instances(self.NETLIST.replace("lib__tieh", "buffer"),
                                         arcs, "lib")

    def test_missing_pin_pair_in_present_instance(self):
        model = self.MODELS.replace("  endspecify", "    (B => Z) = (1,1);\n  endspecify")
        _, arcs, _ = self.timing.unconditional_models(model)
        instances = self.timing.mapped_instances(self.NETLIST, arcs, "lib")
        with self.assertRaisesRegex(ValueError, r"missing SDF arc for u \(cell_a\): B -> Z"):
            self.timing.cell_only_sdf(self.sdf("0.9"), instances)

    def test_missing_conditional_arc_blocks_even_if_pin_pair_is_present(self):
        _, instances = self.models_and_instances()
        sdf = self.sdf("0.9")
        missing = "    (COND B===1'b0\n     (IOPATH A Z (0.55000::0.55000)))\n"
        for replacement in ("", missing.replace("1'b0", "1'b1")):
            with self.subTest(replacement=replacement), self.assertRaisesRegex(
                    ValueError, r"missing SDF arc for u \(cell_a\): A -> Z if B===1'b0"):
                self.timing.cell_only_sdf(sdf.replace(missing, replacement), instances)

    def test_empty_transition_does_not_widen_the_envelope(self):
        self.assertEqual(self.timing.delay_envelope(["()", "(0.3::0.2)"]),
                         "(0.20000::0.30000)")
        self.assertEqual(self.timing.delay_envelope(["()"]), "()")

    def test_paired_input_edges_require_two_unqualified_sdf_arcs(self):
        models = """module edge_cell(A, Z);
  specify
    ifnone // comb arc posedge A
     (posedge A => (Z:A)) = (1.0,1.0);
    ifnone // comb arc negedge A
     (negedge A => (Z:A)) = (1.0,1.0);
  endspecify
endmodule
"""
        _, arcs, pairs = self.timing.unconditional_models(models)
        self.assertEqual(pairs, 1)
        instances = {"u": ("edge_cell", arcs["edge_cell"])}
        line = "    (IOPATH A Z (0.60000::0.50000) (0.55000::0.40000))\n"
        with self.assertRaisesRegex(ValueError, r"missing SDF arc for u \(edge_cell\): A -> Z"):
            self.timing.cell_only_sdf(self.sdf_with_paths("edge_cell", line), instances)
        sdf = self.sdf_with_paths("edge_cell", line * 2)
        _, merged = self.timing.cell_only_sdf(sdf, instances)
        self.assertEqual(merged, 1)

    @unittest.skipUnless(shutil.which("iverilog"), "needs Icarus")
    def test_a_conditional_delay_change_moves_the_waveform(self):
        models, instances = self.models_and_instances()
        bench = """`timescale 1ns/1ps
module core(input a, output z);
  cell_a u(a, 1'b1, z);
endmodule
module tb;
  reg a = 0;
  wire z;
  core c(a, z);
  initial begin $sdf_annotate("t.sdf", c); #10 a = 1; #30 $finish; end
  always @(posedge z) $display("rise %0.3f", $realtime);
endmodule
"""
        seen = []
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            (work / "t.v").write_text(models + bench)
            subprocess.run(["iverilog", "-gspecify", "-Tmax", "-s", "tb",
                            "-o", "t.vvp", "t.v"], cwd=work, check=True)
            for delay in ("0.90000", "3.00000"):
                sdf, _ = self.timing.cell_only_sdf(self.sdf(delay), instances)
                (work / "t.sdf").write_text(sdf)
                proc = subprocess.run(["vvp", "t.vvp", "-sdf-warn"], cwd=work,
                                      capture_output=True, text=True, check=True)
                for line in (proc.stdout + proc.stderr).splitlines():
                    if "SDF WARNING" in line:
                        self.assertIn("TIMINGCHECK not supported", line)
                seen.append(re.findall(r"rise ([\d.]+)", proc.stdout))
        self.assertEqual(seen, [["10.900"], ["13.000"]])

    def test_missing_characterization_blocks_but_one_sided_arcs_pass(self):
        def arc(kind, *tables):
            body = "".join(f"{t}(x) {{ values(\"1\"); }}\n" for t in tables)
            return (f'timing() {{ related_pin : "A" ;\n timing_type : {kind} ;'
                    f"\n{body}}}\n")

        def liberty(*arcs):
            return ('library(l) { cell("c") { pin("Z") {\n' + "".join(arcs)
                    + "} } }\n")

        rise = ("cell_rise", "rise_transition")
        fall = ("cell_fall", "fall_transition")
        check = self.timing.check_characterization
        check(liberty(arc("combinational", *rise, *fall), arc("clear", *fall),
                      arc("preset", *rise), arc("setup_rising")), {"c"})
        for missing in ("cell_rise", "rise_transition", "cell_fall"):
            tables = [t for t in rise + fall if t != missing]
            with self.assertRaisesRegex(ValueError, rf"{missing}: c A -> Z"):
                check(liberty(arc("combinational", *tables)), {"c"})
        with self.assertRaisesRegex(ValueError, "unsupported"):
            check(liberty(arc("mystery")), {"c"})
        with self.assertRaisesRegex(ValueError, "absent"):
            check(liberty(), {"d"})

    @unittest.skipUnless(shutil.which("openroad"), "needs OpenROAD")
    def test_unreadable_liberty_table_blocks_select_and_release(self):
        values = 'values("1, 2", "2, 3");'
        tables = "\n".join(
            f'{table}(delay) {{ index_1("0.1, 0.2"); index_2("0.01, 0.05"); {values} }}'
            for table in self.timing.RISE + self.timing.FALL)
        liberty = f"""library(test) {{
          delay_model : table_lookup;
          time_unit : "1ns";
          capacitive_load_unit(1, pf);
          lu_table_template(delay) {{
            variable_1 : input_net_transition;
            variable_2 : total_output_net_capacitance;
            index_1("0.1, 0.2");
            index_2("0.01, 0.05");
          }}
          cell(buffer) {{
            pin(A) {{ direction : input; }}
            pin(Z) {{
              direction : output;
              function : "A";
              timing() {{
                related_pin : "A";
                timing_sense : positive_unate;
                timing_type : combinational;
                {tables}
              }}
            }}
          }}
        }}"""
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            corner = "ss_125C_4v50"
            deck = work / "lib" / f"{flow.LIB}__{corner}.lib"
            deck.parent.mkdir()
            deck.write_text(liberty)
            read = f"read_liberty {deck}"
            script = work / "read.tcl"
            script.write_text(read + "\n")
            self.assertEqual(flow.run_openroad(script), "")

            deck.write_text(liberty.replace(values, "", 1))
            # Isolate the real Liberty read from the PDK-dependent commands.
            with mock.patch.object(flow, "timing_script",
                                   return_value=[read, "exit", "# release deadline"]):
                paths = flow.release_path(corner, work / "core.v", work, work,
                                          0.05, 1.0)
            release = paths["data_oe_release_path"]
            self.assertEqual(release["status"], "error")
            self.assertRegex(release["error"], r"STA-1257.*cell_rise is missing values")

            instances = {"u": ("buffer", {("A", "Z", ""): 1})}
            with mock.patch.object(flow, "timing_script", return_value=[read, "exit"]):
                with self.assertRaisesRegex(ValueError,
                                            r"STA-1257.*cell_rise is missing values"):
                    flow.select_timing_view(self.timing, corner, 0.05, 1.0,
                                            work / "core.v", work, work, instances)

    def test_partial_annotation_and_short_runs_block(self):
        for invalid in ("", self.result.replace("136", "135"),
                        self.result + "SDF ERROR: sample.sdf: Unable to match ModPath"):
            with self.assertRaises(ValueError):
                self.timing.bench_result(invalid)

    def test_measured_dropout_is_distinct_from_a_blocked_view(self):
        def view(_timing, corner, load, slew, _netlist, _libs, _work, _instances):
            count = int(corner == "ss_125C_4v50" and load == 0.05)
            result = self.timing.bench_result(
                self.result.replace("violations=0", f"violations={count}"))
            return {"paths": {mode: {"slack_ns": 1.0} for mode in ("min", "max")},
                    "simulation": {"min": result, "max": result}}

        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            netlist = work / "test.v"
            netlist.touch()
            pdk = work / "verilog"
            pdk.mkdir()
            (pdk / f"{flow.LIB}.v").write_text(self.MODELS)
            primitives = pdk / "primitives.v"
            primitives.touch()
            with mock.patch.object(flow, "load_module", return_value=self.timing), \
                    mock.patch.object(self.timing, "compile_benches",
                                      return_value=(primitives, 1, {})), \
                    mock.patch.object(flow, "select_timing_view", side_effect=view):
                status, report, reasons = flow.select_checks(netlist, pdk, work / "fail")
            self.assertEqual(status, "FAIL")
            self.assertEqual(len(report["views"]), 10)
            self.assertEqual(len(reasons), 2)
            self.assertTrue(all("select -T" in r and "violations" in r for r in reasons))
            with mock.patch.object(flow, "load_module", return_value=self.timing), \
                    mock.patch.object(self.timing, "compile_benches",
                                      return_value=(primitives, 1, {})), \
                    mock.patch.object(flow, "select_timing_view",
                                      side_effect=ValueError("missing SDF")):
                status, _, reasons = flow.select_checks(netlist, pdk, work / "blocked")
            self.assertEqual(status, "BLOCKED")
            self.assertEqual(len(reasons), 10)


class Sta(unittest.TestCase):
    def report(self, setup=0.0, hold=0.0):
        path = {"status": "ok", "slack_ns": setup, "startpoint": "a",
                "endpoint": "b"}
        hold_path = dict(path, slack_ns=hold)
        release = dict(path, endpoint="data_oe", slack_ns=0.0,
                       transition="fall", arrival_ns=4.5, required_ns=4.5)
        return {"status": "ok", "corners": [
            {"corner": c, "worst_slack_ns": setup, "worst_setup_path": path,
             "worst_hold_slack_ns": hold, "worst_hold_path": hold_path,
             "data_oe_release_path": release.copy(),
             "clock_slew_setup_path": dict(path),
             "clock_slew_hold_path": dict(hold_path)}
            for c in flow.CORNERS]}

    def test_nonnegative_slack_passes_in_both_checks(self):
        for report in (self.report(), self.report(setup=0.25, hold=0.01)):
            self.assertEqual(flow.sta_verdict(report), ("PASS", []))

    def test_negative_slack_is_a_recorded_failure_in_either_check(self):
        for setup, hold, key in ((-1.0, 0.0, "setup_path"),
                                 (0.0, -0.001, "hold_path")):
            status, reasons = flow.sta_verdict(self.report(setup, hold))
            self.assertEqual(status, "FAIL")
            self.assertEqual(len(reasons), 2 * len(flow.CORNERS), reasons)
            self.assertTrue(all(key in r for r in reasons), reasons)
        status, reasons = flow.sta_verdict(self.report(setup=-1.0, hold=-1.0))
        self.assertEqual(status, "FAIL")
        self.assertEqual(len(reasons), 4 * len(flow.CORNERS), reasons)

    def test_clock_slew_hold_miss_alone_fails(self):
        report = self.report(setup=1.0, hold=0.001)
        report["corners"][3]["clock_slew_hold_path"]["slack_ns"] = -0.004774
        self.assertEqual(flow.sta_verdict(report), ("FAIL", [
            "ff_n40C_5v50: clock_slew_hold_path slack -0.005 ns"]))

    def test_missing_estimates_are_blocked(self):
        for change in (lambda r: r.update(corners=[]),
                       lambda r: r.update(status="error"),
                       lambda r: r["corners"].pop(),
                       lambda r: r["corners"][0].pop("worst_hold_path"),
                       lambda r: r["corners"][0].pop("data_oe_release_path"),
                       lambda r: r["corners"][0]["data_oe_release_path"].update(
                           slack_ns=None),
                       lambda r: r["corners"][0].update(worst_slack_ns=None)):
            # alone, and beside a measured miss: no result either way
            for slack in (0.0, -1.0):
                report = self.report(setup=slack)
                change(report)
                status, reasons = flow.sta_verdict(report)
                self.assertEqual(status, "BLOCKED")
                self.assertTrue(reasons)

    def test_release_miss_alone_is_written_to_the_evidence_tree(self):
        report = self.report(setup=1.23, hold=1.04)
        report["corners"][1]["data_oe_release_path"].update(
            arrival_ns=5.38, slack_ns=-0.88)
        status, reasons = flow.sta_verdict(report)
        self.assertEqual(status, "FAIL")
        self.assertEqual(reasons, [
            "ss_125C_4v50: data_oe_release_path slack -0.880 ns"])
        rec = flow.finish({}, status, report, reasons)
        with tempfile.TemporaryDirectory() as tmp, \
                mock.patch.multiple(flow, REPO=Path(tmp), EVID=Path(tmp)), \
                contextlib.redirect_stdout(io.StringIO()):
            flow.write_evidence({"sta-max": rec})
            saved = json.loads((flow.EVID / "cpu-sta-max.json").read_text())
            self.assertEqual(saved["flow"]["verdict"], "FAIL")
            self.assertEqual(saved["corners"][1]["data_oe_release_path"]["slack_ns"],
                             -0.88)
            self.assertEqual(flow.check({"sta-max": rec}, {}), 1)

    def test_release_measures_falling_enable_on_the_final_netlist(self):
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp)
            netlist = work / "repaired.v"

            def report(script, arrival=5.38e-9, hold=-4e-12):
                flow.dump(script.with_suffix(".json"), {"checks": [{
                    "startpoint": "_2036_/Q", "endpoint": "data_oe",
                    "path_type": "max", "data_arrival_time": arrival,
                    "required_time": 4.5e-9, "slack": 4.5e-9 - arrival}]})
                for mode, slacks in (("max", (2e-9, 1e-9)),
                                     ("min", (3e-9, hold))):
                    flow.dump(work / f"{mode}-ss_125C_4v50.json", {"checks": [
                        {"startpoint": "a", "endpoint": "b", "path_type": mode,
                         "slack": slack} for slack in slacks]})
                return ""

            with mock.patch.object(flow, "run_openroad", side_effect=report) as run:
                paths = flow.release_path("ss_125C_4v50", netlist, work, work,
                                          0.05, 1.0)
            path = paths["data_oe_release_path"]
            self.assertEqual(paths["clock_slew_setup_path"]["slack_ns"], 1.0)
            self.assertEqual(paths["clock_slew_hold_path"]["slack_ns"], -0.004)
            text = run.call_args[0][0].read_text()
            self.assertIn(f"read_verilog {netlist}", text)
            self.assertIn("set_load 0.05 [all_outputs]", text)
            self.assertIn("set_input_transition 1.0 ", text)
            self.assertIn("set_clock_transition 1.0 [get_clocks clk]", text)
            # setup and hold are read before the OUT release deadline
            self.assertLess(text.index("report_checks -path_delay min"),
                            text.index("set_output_delay -max -fall"))
            self.assertIn("set_output_delay -min -1.0 -clock clk "
                          "[get_ports {data_oe}]", text)
            self.assertIn("set_output_delay -max 25.0 -clock clk "
                          "[get_ports {data_oe}]", text)
            self.assertIn("set_output_delay -max -fall 95.0 -clock clk "
                          "[get_ports data_oe]", text)
            self.assertIn("report_checks -path_delay max -fall_to "
                          "[get_ports data_oe]", text)
            self.assertEqual(path["arrival_ns"], 5.38)
            self.assertEqual(path["required_ns"], 4.5)
            self.assertAlmostEqual(path["slack_ns"], -0.88)

            def engine_result(cmd, **kwargs):
                report(Path(cmd[-1]), arrival=3.456e-9, hold=4e-12)
                return subprocess.CompletedProcess(
                    cmd, 0, "[WARNING ODB-0220] obsolete LEF statement\n", stderr)

            liberty_warning = ("[WARNING STA-1257] slow.lib line 42, "
                               "cell_fall is missing values.\n")
            for stderr, expected in (("", "PASS"), (liberty_warning, "BLOCKED")):
                with self.subTest(expected=expected):
                    with mock.patch.object(flow, "run_group", side_effect=engine_result):
                        paths = flow.release_path("ss_125C_4v50", netlist, work, work,
                                                  0.05, 1.0)
                    sta_report = self.report()
                    sta_report["corners"][1].update(paths)
                    status, reasons = flow.sta_verdict(sta_report)
                    self.assertEqual(status, expected)
                    if stderr:
                        self.assertEqual({p["status"] for p in paths.values()}, {"error"})
                        self.assertIn("cell_fall is missing values", "\n".join(reasons))

            # A new run with no report must never reuse the previous one.
            with mock.patch.object(flow, "run_openroad", return_value=""):
                paths = flow.release_path("ss_125C_4v50", netlist, work, work,
                                          0.05, 1.0)
            self.assertEqual({p["status"] for p in paths.values()}, {"error"})
            self.assertEqual(len(paths), 3)


class Hold(unittest.TestCase):
    """The hold repair's log readings, on OpenROAD's own report format."""

    LOG = """=== HOLD BEFORE ===
min_delay/hold group clk
                                      Required    Actual
Endpoint                                 Delay     Delay     Slack
------------------------------------------------------------------
prog_addr[2] (output)                   1.5000    0.4683   -1.0317 (VIOLATED)
_2043_/D (gf180mcu_fd_sc_mcu7t5v0__dffrnq_1)    0.5794    0.4078   -0.1717 (VIOLATED)
[WARNING EST-0027] no estimated parasitics. Using wire load models.
[INFO RSZ-0046] Found 2 endpoints with hold violations.
Iteration | Resized | Buffers | Cloned Gates |   Area   |   WNS   |   TNS   | Endpoint
--------------------------------------------------------------------------------------
        0 |       0 |       0 |            0 |    +0.0% |  -1.032 | -1.204 | prog_addr[2]
    final |       0 |       2 |            0 |    +8.1% |   0.009 |   0.000 | prog_addr[1]
----------------------------------------------------------------------------------
[INFO RSZ-0032] Inserted 2 hold buffers.
[INFO RSZ-0506] Runtime: 0.22s
=== HOLD AFTER ===
No paths found.

Startpoint: rst_n (input port clocked by clk)
Endpoint: _1912_ (removal check against rising-edge clock clk)
Path Group: asynchronous
Path Type: min
                                49.2952   slack (MET)

Startpoint: _1913_ (rising edge-triggered flip-flop clocked by clk)
Endpoint: prog_addr[1] (output port clocked by clk)
Path Group: clk
Path Type: min
                                 0.0085   slack (MET)

Startpoint: prog_data[1] (input port clocked by clk)
Endpoint: select[1] (output port clocked by clk)
Path Group: clk
Path Type: min
                                 0.0200   slack (MET)
"""

    def test_violators_are_read_per_section(self):
        self.assertEqual(flow.hold_violators(self.LOG, "BEFORE"),
                         ["prog_addr[2] (-1.0317)", "_2043_/D (-0.1717)"])
        self.assertEqual(flow.hold_violators(self.LOG, "AFTER"), [])

    def test_clean_view_reports_no_violators(self):
        clean = self.LOG.replace(self.LOG[self.LOG.index(
            "min_delay/hold group clk"):self.LOG.index(
            "[WARNING EST-0027]")], "No paths found.\n")
        self.assertEqual(flow.hold_violators(clean, "BEFORE"), [])

    def test_the_script_constraints_are_the_sta_ones(self):
        import tempfile
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            tcl = flow.hold_script(tmp / "h.tcl", "ff_n40C_5v50",
                                   Path("/l/x.lib"), Path("/l"),
                                   Path("/l/n.v"), Path("/l/out.v"))
            text = tcl.read_text()
        self.assertIn("read_liberty /l/x.lib", text)
        self.assertIn("set_clock_transition 0.1 [get_clocks clk]", text)
        self.assertIn("read_verilog /l/n.v", text)
        self.assertIn("[get_ports {prog_data[0]}]", text)
        self.assertIn("set_input_delay -min 1.0 -clock clk [get_ports {prog_data[0]}]",
                      text)
        self.assertIn("set_input_delay -max 75.0 -clock clk [get_ports {prog_data[0]}]",
                      text)
        self.assertIn("set_output_delay -min -1.0 -clock clk [get_ports {strobe[7]}]",
                      text)
        self.assertIn("set_output_delay -max 25.0 -clock clk [get_ports {strobe[7]}]",
                      text)
        self.assertIn("set_output_delay -max 12.5 -clock clk [get_ports {select[7]}]",
                      text)
        self.assertIn("set_output_delay -max 87.5 -clock clk [get_ports {ack}]",
                      text)
        self.assertIn("set_input_transition 0.1 ", text)
        self.assertIn("set_load 0.01 [all_outputs]", text)
        self.assertIn("set_false_path -from [get_ports irq]", text)
        self.assertEqual(text.count("repair_timing -hold"), 1)
        # data_oe gets its own stage, once, before the repair, and no state
        self.assertNotIn("findITerm CLK", text)
        self.assertEqual(
            re.findall(r"findMaster gf180mcu_fd_sc_mcu7t5v0__(\w+)\]", text),
            ["clkbuf_1", "buf_20", "inv_1", "inv_8"])
        self.assertLess(text.index("data_oe_stage1"), text.index("repair_timing"))
        self.assertIn("write_verilog /l/out.v", text)
        self.assertNotIn("set_input_delay", text.split("set_false_path")[1])

    def test_hold_netlist_keeps_internal_enable_loads_on_the_flip_flop(self):
        checker = load("check_no_adder", "tools/check_no_adder.py")
        netlists = REPO / "flow/netlists"

        def read_core(stage):
            path = netlists / f"adderless_core_{stage}.v"
            return checker.Parser(path.read_text()).modules()["adderless_core"]

        def pins_on(core, net):
            return {(inst, pin) for _, inst, pins in core.instances
                    for pin, bits in pins.items() if (net, None) in bits}

        original = pins_on(read_core("synth"), "data_oe")
        repaired = read_core("hold")
        self.assertEqual(pins_on(repaired, "data_oe_int"),
                         original | {("data_oe_stage1", "I")})
        self.assertEqual(pins_on(repaired, "data_oe"), {("data_oe_stage4", "ZN")})

    def test_hold_repair_reads_the_same_constraints_as_sta(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp = Path(tmp)
            (tmp / "src").mkdir()
            (tmp / "src" / "n.v").write_text(
                "module adderless_core(); endmodule\n")
            req = flow.sta_request(tmp / "r.json", tmp / "src" / "n.v",
                                   0.01, 0.1)
            cons = json.loads(req.read_text())["constraints"]
            later = flow.hold_script(tmp / "later.tcl", flow.HOLD_ORDER[1],
                                     tmp / "x.lib", tmp, tmp / "n.v", tmp / "out.v")
            self.assertNotIn("dbInst_create", later.read_text())
            self.assertNotIn("replace_cell", later.read_text())
            final = flow.hold_script(tmp / "final.tcl", flow.HOLD_ORDER[-1],
                                     tmp / "x.lib", tmp, tmp / "n.v", tmp / "out.v")
            tcl = final.read_text()
            self.assertLess(tcl.index("repair_timing"), tcl.index("replace_cell"))
            self.assertLess(tcl.index("replace_cell"), tcl.index("HOLD AFTER"))
        self.assertEqual(cons, flow.sdc(flow.HOLD_LOAD_PF, flow.HOLD_SLEW_NS))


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
            return flow.check(records, published)

    def test_blocked_record_keeps_the_committed_evidence(self):
        kept = self.root / "evidence" / "cpu-sim.json"
        flow.dump(kept, {"old": True})
        with contextlib.redirect_stdout(io.StringIO()):
            flow.write_evidence({"sim": flow.finish({}, "BLOCKED")})
        self.assertEqual(json.loads(kept.read_text()), {"old": True})
        self.assertTrue((self.root / flow.WORK / "blocked-sim.json").exists())

    def test_hold_timeout_blocks_the_view_and_preserves_evidence(self):
        kept = flow.EVID / "cpu-hold.json"
        flow.dump(kept, {"old": True})
        netlist = self.root / "synth.v"
        netlist.write_text("module adderless_core(); endmodule\n")
        timeout = subprocess.TimeoutExpired("openroad", flow.KLT_TIMEOUT_S)
        with mock.patch.object(flow, "run_group", side_effect=timeout):
            result = flow.hold_repair(None, netlist, self.root,
                                      self.root / flow.WORK / "hold")
        self.assertIsNone(result["netlist"])
        self.assertEqual(result["status"], "BLOCKED")
        record = flow.finish({}, result["status"], reasons=result["reasons"])
        with contextlib.redirect_stdout(io.StringIO()):
            flow.write_evidence({"hold": record})
        self.assertEqual(json.loads(kept.read_text()), {"old": True})
        blocked = self.root / flow.WORK / "blocked-hold.json"
        saved = json.loads(blocked.read_text())["flow"]
        self.assertEqual(saved["verdict"], "BLOCKED")
        self.assertEqual(saved["reasons"], [
            f"{flow.HOLD_ORDER[0]}: OpenROAD did not complete within "
            f"{flow.KLT_TIMEOUT_S}s"])

    def test_missing_reference_trace_blocks_the_mapped_agreement(self):
        programs = ["taken_jz"]
        report = {"status": "pass", "tests": [
            {"name": f"t{i}", "status": "passed"}
            for i in range(len(programs) + 2)]}
        with mock.patch.object(suite, "TRACES", self.root / "committed"):
            status, reasons, rows = flow.agreement_verdict(
                report, self.root / "fresh", False, programs)
        self.assertEqual((status, rows), ("BLOCKED", 0))
        self.assertIn("taken_jz", reasons[0])
        self.assertEqual(flow.worse("PASS", status), "BLOCKED")

    def test_published_report_is_checked(self):
        path = self.root / "cpu-mapped.json"
        published = {"sim": (path, {"provenance": {"netlist_sha256": "a"}})}
        records = {"sim": flow.finish({}, "PASS")}
        with contextlib.redirect_stdout(io.StringIO()):
            flow.write_evidence(records)
        self.assertEqual(self.check(records, published), 2)
        flow.dump(path, published["sim"][1])
        self.assertEqual(self.check(records, published), 0)
        flow.dump(path, {"provenance": {"netlist_sha256": "b"}})
        self.assertEqual(self.check(records, published), 1)

    def test_check_reports_the_first_eight_drift_paths_in_order(self):
        path = self.root / "cpu-mapped.json"
        flow.dump(path, {"views": [0] * 10, "cells": []})
        fresh = {"views": [1] * 10, "cells": ["buf"]}
        records = {"sim": flow.finish({}, "PASS")}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            flow.write_evidence(records)
            status = flow.check(records, {"mapped": (path, fresh)})

        expected = ["/cells", *(f"/views/{i}" for i in range(7))]
        self.assertEqual(status, 1)
        self.assertIn("mapped: committed evidence FAILS to reproduce at "
                      + ", ".join(expected), output.getvalue().splitlines())

    def test_reinstall_time_is_not_drift_but_the_pdk_revision_is(self):
        def synth(synced, version):
            pdk = {"install": {"synced": synced, "version": version}}
            return {"synth": flow.finish({}, "PASS", {"pdk": pdk})}
        with contextlib.redirect_stdout(io.StringIO()):
            flow.write_evidence(synth("then", "rev-a"))
        self.assertEqual(self.check(synth("now", "rev-a"), {}), 0)
        self.assertEqual(self.check(synth("then", "rev-b"), {}), 1)

    def test_the_sta_engine_version_is_optional_but_not_free(self):
        def sta(**reading):
            tools = {"tool_versions": {"openroad": "26Q3"}}
            return {"sta-max": flow.finish(tools, "PASS", reading)}
        with contextlib.redirect_stdout(io.StringIO()):
            flow.write_evidence(sta(engine_version="26Q3"))
        for reading in ({}, {"engine_version": None}, {"engine_version": "26Q3"}):
            self.assertEqual(self.check(sta(**reading), {}), 0, reading)
        self.assertEqual(self.check(sta(engine_version="24Q1"), {}), 1)
        self.assertTrue(flow.sta_version_reasons({"engine_version": "24Q1"}, "26Q3"))
        self.assertEqual(flow.sta_version_reasons(
            {"engine_version": "26Q3"}, "OpenROAD 26Q3"), [])

    def test_a_run_without_a_record_is_blocked(self):
        self.assertEqual(self.check({}, {}), 2)

    def test_request_identity_ignores_where_the_checkout_is(self):
        def identity(root, agreement):
            pdk, sdir = root / "pdk", root / "flow/build/sim"
            inputs = ({"module": flow.AGREEMENT_MODULE, "traces": sdir / "traces"}
                      if agreement else {})
            with mock.patch.object(flow, "REPO", root):
                req = flow.fv_request(sdir / "request.json", sdir / "n.v",
                                      sdir / "map.json", pdk, **inputs)
                return flow.request_identity(req, pdk)
        for agreement in (False, True):
            self.assertEqual(identity(self.root / "one", agreement),
                             identity(self.root / "deeper/two", agreement))


class RequestWriter(unittest.TestCase):
    """The one cocotb request writer, flow.fv_request, serves the mapped
    CPU suites and every simulation of the with-adder comparison
    (issue #99): the directed and the agreement suite, with and without a
    state map, the sources in compile order."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.pdk = self.root / "pdk"
        patch = mock.patch.object(flow, "REPO", self.root)
        patch.start()
        self.addCleanup(patch.stop)

    def request(self, core, smap, **inputs):
        sdir = self.root / "flow/build/sim"
        req = flow.fv_request(sdir / "request.json", core, smap, self.pdk,
                              **inputs)
        return json.loads(req.read_text())

    def test_directed_request(self):
        sdir = self.root / "flow/build/sim"
        self.assertEqual(
            self.request(sdir / "hold/adderless_core_hold.v",
                         sdir / "state-map.json"),
            {"sources": ["hold/adderless_core_hold.v",
                         "../../../rtl/adderless_cpu.v",
                         "../../../verification/tb_cpu.v",
                         "../../../pdk/primitives.v",
                         "../../../pdk/gf180mcu_fd_sc_mcu7t5v0.v"],
             "hdl_toplevel": "tb_cpu", "engine": "icarus",
             "testbench": {"module": "test_cpu",
                           "search_path": "../../../verification"},
             "options": {"random_seed": 1, "defines": {"FUNCTIONAL": None}},
             "env": {"ADDERLESS_STATE_MAP": str(sdir / "state-map.json")}})

    def test_agreement_request(self):
        """The directed one, pointed at test_agreement with the trace
        directory added."""
        sdir = self.root / "flow/build/sim"
        netlist = sdir / "hold/adderless_core_hold.v"
        directed = self.request(netlist, sdir / "state-map.json")
        doc = self.request(netlist, sdir / "state-map.json",
                           module=flow.AGREEMENT_MODULE, traces=sdir / "traces")
        self.assertEqual(doc, {
            **directed,
            "testbench": {**directed["testbench"], "module": "test_agreement"},
            "env": {**directed["env"],
                    "ADDERLESS_TRACE_DIR": str(sdir / "traces")}})

    def test_rtl_request_has_no_state_map(self):
        """The comparison's RTL suites and its product-RTL control: a
        module from another search path, nothing to map."""
        doc = self.request(self.root / "rtl/adderless_core.v", None,
                           module="test_adder_ref_cpu",
                           search=self.root / "variants/adder_ref")
        self.assertEqual(doc["sources"][:3], ["../../../rtl/adderless_core.v",
                                              "../../../rtl/adderless_cpu.v",
                                              "../../../verification/tb_cpu.v"])
        self.assertEqual(doc["testbench"],
                         {"module": "test_adder_ref_cpu",
                          "search_path": "../../../variants/adder_ref"})
        self.assertEqual(doc["env"], {})

    def test_the_committed_mapped_evidence_ran_these_requests(self):
        """At the flow's own paths, each request's identity is the one in
        its committed record's provenance."""
        for step, names in (
                ("sim", ("cpu-mapped.json", "cpu-mapped-agreement.json")),
                ("sim_control", ("cpu-mapped-control.json",
                                 "cpu-mapped-agreement-control.json"))):
            sdir = self.root / flow.WORK / step
            netlist, smap = sdir / "hold/adderless_core_hold.v", sdir / "state-map.json"
            req = flow.fv_request(sdir / "request.json", netlist, smap, self.pdk)
            areq = flow.fv_request(sdir / "request-agreement.json", netlist, smap,
                                   self.pdk, module=flow.AGREEMENT_MODULE,
                                   traces=sdir / "agreement-traces")
            for path, name in ((req, names[0]), (areq, names[1])):
                record = json.loads((REPO / "verification/evidence" / name).read_text())
                self.assertEqual(flow.request_identity(path, self.pdk),
                                 record["provenance"]["request_sha256"], name)


class RoutedPreflight(unittest.TestCase):
    def test_missing_route_record_preserves_smoke_configuration(self):
        routed = load("routed_checks", "flow/routed_checks.py")
        import smoke

        before = vars(smoke).copy()
        with tempfile.TemporaryDirectory() as empty, \
                mock.patch.object(routed.cpu, "EVID", Path(empty)):
            with self.assertRaises(FileNotFoundError) as raised:
                routed.observe(Path("klt"), {})
            self.assertEqual(Path(raised.exception.filename), Path(empty) / "cpu-par.json")
        for name, value in before.items():
            self.assertIs(getattr(smoke, name), value, name)


class MappedAgreementControl(unittest.TestCase):
    """The mapped control uses the shared named-test check on the committed
    mapped control report, with committed RTL traces for row counting."""

    # how one named test is broken -> the reason it is missed with
    BROKEN = (("absent", "absent"), ("passed", "passed"),
              ("unrelated", "failed for another reason: TypeError: boom"),
              ("missing", "failed for another reason: "),
              ("null", "failed for another reason: "))

    @classmethod
    def setUpClass(cls):
        cls.programs = list(suite.Suite().programs)
        cls.report = json.loads((REPO / "verification" / "evidence" /
                                 "cpu-mapped-agreement-control.json")
                                .read_text(encoding="utf-8"))
        cls.traces = REPO / "verification" / "agreement" / "traces"

    def verdict(self, report, trace_dir):
        return flow.agreement_verdict(report, trace_dir, True, self.programs)

    def no_traces(self):
        """A trace directory with no file in it."""
        path = Path(tempfile.mkdtemp(prefix="agreement-none-"))
        self.addCleanup(shutil.rmtree, path, ignore_errors=True)
        return path

    def with_messages(self, message):
        """The committed control report with every named test's
        message replaced by `message`."""
        return self.broken(self.report["tests"], MUST_FAIL,
                           "unrelated", message)

    @staticmethod
    def broken(tests, names, how, message="TypeError: boom"):
        """`tests` with each of `names` broken the given way."""
        copy = json.loads(json.dumps(tests))
        by_name = {t["name"]: t for t in copy}
        for name in names:
            test = by_name[name]
            if how == "passed":
                test["status"] = "passed"
            elif how == "unrelated":
                test["error_message"] = message
            elif how == "missing":
                test.pop("error_message", None)
            elif how == "null":
                test["error_message"] = None
        if how == "absent":
            copy = [t for t in copy if t["name"] not in names]
        return copy

    def test_committed_report_and_traces_pass(self):
        status, reasons, rows = self.verdict(self.report, self.traces)
        failed = [t["name"] for t in self.report["tests"]
                  if t["status"] == "failed"]
        self.assertEqual(status, "PASS", reasons)
        self.assertGreater(rows, 0)
        self.assertEqual(reasons, [f"mutant fails {len(failed)} of "
                                   f"{len(self.report['tests'])} "
                                   f"agreement tests: {failed}"])

    def test_wrong_or_null_message_fails_with_no_row_counted(self):
        for message in ("TypeError: boom", None):
            report = dict(self.report, tests=self.with_messages(message))
            status, reasons, rows = self.verdict(report, self.traces)
            self.assertEqual((status, rows), ("FAIL", 0),
                             (message, reasons))
            self.assertEqual(len(reasons), 1)
            self.assertIn("mutant did not fail on a trace mismatch",
                          reasons[0])
            for name in MUST_FAIL:
                self.assertIn(f"'{name}': 'failed for another reason: ",
                              reasons[0])

    def test_missing_traces_alone_block(self):
        status, reasons, rows = self.verdict(self.report, self.no_traces())
        self.assertEqual((status, rows), ("BLOCKED", 0), reasons)
        self.assertEqual(reasons, ["no trace row was compared"])

    def test_missing_traces_and_a_wrong_message_fail(self):
        # the names are checked before the rows are counted, so unlike
        # the RTL control a complete run whose named tests fail for
        # another reason is FAIL with nothing compared
        report = dict(self.report, tests=self.with_messages("TypeError: boom"))
        status, reasons, rows = self.verdict(report, self.no_traces())
        self.assertEqual((status, rows), ("FAIL", 0), reasons)
        self.assertIn("another reason", reasons[0])

    def test_each_named_test_is_missed_on_its_own(self):
        tests = {t["name"]: t for t in self.report["tests"]}
        self.assertEqual(missed_named_tests(tests), {})
        for name in MUST_FAIL:
            for how, reason in self.BROKEN:
                copy = {t["name"]: t for t in self.broken(
                    self.report["tests"], [name], how)}
                self.assertEqual(missed_named_tests(copy),
                                 {name: reason}, (name, how))

    def test_each_caller_formats_its_own_excerpt(self):
        # the RTL control quotes the first 120 characters; the mapped
        # control keeps them plain
        name = MUST_FAIL[0]
        tests = {t["name"]: t for t in self.broken(
            self.report["tests"], [name], "unrelated", "x" * 200)}
        self.assertEqual(missed_named_tests(tests, repr),
                         {name: "failed for another reason: "
                                + repr("x" * 120)})
        self.assertEqual(missed_named_tests(tests),
                         {name: "failed for another reason: " + "x" * 120})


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

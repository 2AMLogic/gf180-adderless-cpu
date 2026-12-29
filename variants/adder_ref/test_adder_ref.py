"""Hermetic tests of the adder-ref variant (DR-0006, issue #87).

Standard library only: the generator, the assembler, the simulator, the
agreement manifest and its committed traces, the workloads and the
comparison flow's verdict functions.  No simulator, PDK or network.

    make adder-ref-tests
    python3 -I -B variants/adder_ref/test_adder_ref.py

(Run directly, not by discovery: the two cocotb modules beside it are
named test_*.py too and need cocotb.)
"""

import contextlib
import copy
import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from threading import Event
from unittest.mock import patch

HERE = os.path.dirname(os.path.abspath(__file__))
REPO = os.path.normpath(os.path.join(HERE, "..", ".."))
# `verification` must end up before `tools`: tools/agreement.py would
# otherwise shadow the `agreement` package (as flow/flow_cpu.py notes).
for p in (os.path.join(REPO, "tools"), os.path.join(REPO, "flow"),
          os.path.join(REPO, "verification"), HERE):
    if p not in sys.path:
        sys.path.insert(0, p)

import adder_ref_asm  # noqa: E402
import adder_ref_sim  # noqa: E402
import agreement_ref  # noqa: E402
import generate  # noqa: E402
import workloads  # noqa: E402
from agreement import compare, suite, traces  # noqa: E402

sys.path.insert(0, os.path.join(REPO, "asm"))
sys.path.insert(0, os.path.join(REPO, "sim"))
import adderless_asm  # noqa: E402
import adderless_sim  # noqa: E402
import bench  # noqa: E402

ADD_BYTES = [0x70 | r for r in range(1, 8)]      # R0..R6 -> 0x71..0x77


def image(source):
    return adder_ref_asm.assemble(source).image


def run(source, cycles, ports=None):
    cpu = adder_ref_sim.Cpu(image(source), bench.Bench(ports=ports or {}))
    return [cpu.step() for _ in range(cycles)], cpu


class Generator(unittest.TestCase):
    def test_the_committed_core_is_the_derivation_of_the_product_core(self):
        product = Path(REPO, "rtl/adderless_core.v").read_text()
        variant = generate.derive(product)
        self.assertEqual(variant, generate.VARIANT.read_text())
        self.assertEqual(generate.main([]), 0)

    def test_the_derivation_changes_only_the_header_and_the_shl_arm(self):
        product = Path(REPO, "rtl/adderless_core.v").read_text()
        variant = generate.VARIANT.read_text()
        body = variant[variant.index("`timescale"):]
        self.assertEqual(body.count("{1'b0, a} + {1'b0, rs}"), 1,
                         "exactly one word-level add")
        self.assertNotIn("+", product)
        self.assertIn("if (prog_data[2:0] == 3'd0) begin", body)
        self.assertIn("{c_d, wdata} = {1'b0, a} + {1'b0, rs};", body)
        # the product's arm, restored, gives the product's body back
        restored = variant.replace(generate.SHL_ARMS[1], generate.SHL_ARMS[0])
        self.assertEqual(restored[restored.index("`timescale"):],
                         product[product.index("`timescale"):])

    def test_a_changed_product_core_is_detected(self):
        with tempfile.TemporaryDirectory() as tmp:
            core = Path(tmp, "adderless_core.v")
            core.write_text(Path(REPO, "rtl/adderless_core.v").read_text()
                            .replace("3'b110: begin            // SHL",
                                     "3'b110: begin            // edited"))
            saved = generate.CORE
            generate.CORE = core
            try:
                with self.assertRaises(ValueError):
                    generate.derive(core.read_text())
            finally:
                generate.CORE = saved


class Assembler(unittest.TestCase):
    def test_add_encodes_on_the_shl_slot_aliases(self):
        for r, byte in enumerate(ADD_BYTES, 1):
            prog = adder_ref_asm.assemble(f"        ADD  A,R{r - 1}\n")
            self.assertEqual(prog.image[0], byte)
            self.assertEqual(prog.statements[0].cycles, "1")
        self.assertEqual(image("        SHL\n")[0], 0x70, "SHL keeps 0x70")
        self.assertEqual(image("        SHR\n")[0], 0x78)

    def test_add_a_a_and_other_forms_are_errors(self):
        for text in ("ADD A,A", "ADD R0,A", "ADD A", "ADD A,R0,R1", "ADD #1",
                     "ADD", "SUB A,R0", "ADC A,R0", "ADD A,R7", "ADDC A,R0"):
            with self.assertRaises(adder_ref_asm.AsmError, msg=text):
                adder_ref_asm.assemble(f"        {text}\n")

    def test_the_product_assembler_still_rejects_add(self):
        """The variant is a separate module: nothing leaked into the product."""
        for text in ("ADD A,R0", "add a,r0"):
            with self.assertRaises(adderless_asm.AsmError):
                adderless_asm.assemble(f"        {text}\n")
        with self.assertRaisesRegex(adderless_asm.AsmError, "no adder"):
            adderless_asm.assemble("        ADD A,R0\n")
        with self.assertRaisesRegex(adder_ref_asm.AsmError, "no adder"):
            adder_ref_asm.assemble("        SUB A,R0\n")

    def test_every_product_opcode_encodes_the_same(self):
        """All 206 defined product opcodes: same bytes, same cycle counts."""
        sample = ["MOV A,R0", "MOV R6,A", "INC A", "DEC R6", "AND A,R5", "OR A,R0",
                  "XOR A,R6", "CMP A,R1", "SHL", "SHR", "JMP 0x7FF", "JZ 0", "JNZ 1",
                  "JC 2", "JNC 3", "LDA A,#0xFF", "MOV R3,#0", "OUT #7", "IN #0",
                  "RET", "REI", "WAI", "NOP", "CLC", "STC", "CALL 0x700"]
        for s in sample:
            a = adderless_asm.assemble(f"        {s}\n")
            b = adder_ref_asm.assemble(f"        {s}\n")
            self.assertEqual((a.image[0], a.statements[0].cycles),
                             (b.image[0], b.statements[0].cycles), s)

    def test_listing_and_cycles(self):
        prog = adder_ref_asm.assemble("        LDA  A,#1\n        ADD  A,R0\n")
        self.assertIn("ADD  A,R0", prog.listing())
        self.assertEqual([s.cycles for s in prog.statements if s.mnemonic],
                         ["2", "1"])


class Simulator(unittest.TestCase):
    def test_add_semantics_on_every_encoding(self):
        edges = (0x00, 0x01, 0x7F, 0x80, 0xFE, 0xFF)
        base = image("        LDA  A,#0\n        MOV  R0,#0\n        NOP\n")
        for r, byte in enumerate(ADD_BYTES, 1):
            for a in edges:
                for v in edges:
                    rom = bytearray(base)
                    rom[1], rom[3] = a, v
                    rom[2] = 0xC0 | (r << 1)         # MOV R(r-1),#v
                    rom[4] = byte
                    cpu = adder_ref_sim.Cpu(bytes(rom), bench.Bench())
                    for _ in range(5):
                        cpu.step()
                    total = a + v
                    self.assertEqual((cpu.a, cpu.c, cpu.z),
                                     (total & 0xFF, total >> 8, int(total & 0xFF == 0)),
                                     f"{byte:#04x}: {a:#04x} + {v:#04x}")
                    self.assertEqual(cpu.r[r - 1], v, "the addend changed")

    def test_dr0006_admission_cases(self):
        for byte in ADD_BYTES:
            rom = bytearray(image("        LDA  A,#0xFF\n        MOV  R0,#0x01\n"
                                  "        NOP\n"))
            rom[2] = 0xC0 | ((byte & 7) << 1)
            rom[4] = byte
            cpu = adder_ref_sim.Cpu(bytes(rom), bench.Bench())
            rows = [cpu.step() for _ in range(6)]
            self.assertEqual((rows[5]["a"], rows[5]["z"], rows[5]["c"]), (0x00, 1, 1))
            rom[1], rom[3] = 0x01, 0x02
            cpu = adder_ref_sim.Cpu(bytes(rom), bench.Bench())
            rows = [cpu.step() for _ in range(6)]
            self.assertEqual((rows[5]["a"], rows[5]["z"], rows[5]["c"]), (0x03, 0, 0))

    def test_add_is_one_cycle_and_writes_only_a(self):
        rows, cpu = run("        LDA  A,#0x40\n        MOV  R0,#0x20\n"
                        "        ADD  A,R0\n        NOP\n", 5)
        self.assertEqual([r["pc"] for r in rows], [0, 1, 2, 3, 4])
        self.assertEqual((cpu.a, cpu.r[0]), (0x60, 0x20))
        self.assertEqual(cpu.c, 0)

    def test_canonical_shl_and_shr_aliases_are_unchanged(self):
        rom = bytearray(image("        LDA  A,#0x81\n        NOP\n"))
        for byte, want, c in ((0x70, 0x02, 1), (0x79, 0x40, 1), (0x7F, 0x40, 1)):
            rom[2] = byte
            cpu = adder_ref_sim.Cpu(bytes(rom), bench.Bench())
            rows = [cpu.step() for _ in range(4)]
            self.assertEqual((rows[3]["a"], rows[3]["c"]), (want, c), hex(byte))

    def test_reserved_opcodes_still_halt(self):
        reserved = ([0x80 | ccc << 3 | a for ccc in (5, 6, 7) for a in range(8)]
                    + [0xC1 | r << 1 for r in range(8)]
                    + list(range(0xE6, 0xF0)) + list(range(0xF8, 0x100)))
        self.assertEqual(len(set(reserved)), 50)
        for byte in reserved:
            cpu = adder_ref_sim.Cpu(bytes([byte]) + image("        NOP\n")[1:],
                                    bench.Bench())
            cpu.step()
            self.assertEqual((cpu.halt, cpu.pc), (1, 1), hex(byte))

    def test_add_reads_its_register(self):
        cpu = adder_ref_sim.Cpu(image("        ADD  A,R0\n"), bench.Bench())
        with self.assertRaises(adder_ref_sim.UnwrittenRead):
            cpu.step()

    def test_the_product_simulator_still_shifts_on_0x71(self):
        cpu = adderless_sim.Cpu(image("        LDA  A,#0x81\n        NOP\n"), bench.Bench())
        rom = bytearray(cpu.image)
        rom[2] = 0x71
        cpu.image = bytes(rom)
        for _ in range(3):
            cpu.step()
        self.assertEqual((cpu.a, cpu.c), (0x02, 1))


class AgreementSuite(unittest.TestCase):
    def test_the_suite_is_the_product_one_plus_add(self):
        S = agreement_ref.LOADED
        self.assertEqual(len(S.shared), 23)
        self.assertNotIn("shift_alias", S.programs)
        self.assertEqual(sorted(S.add), ["add_admission", "add_irq", "add_loop",
                                          "add_registers", "add_unwritten",
                                          "add_wrap", "shr_alias"])
        self.assertEqual(len(S.programs), 30)

    def test_every_program_assembles_and_the_simulator_runs_it(self):
        for run_ in agreement_ref.LOADED.runs():
            self.assertEqual(len(run_.image()), 2048)
            result = agreement_ref.simulate(run_)
            if run_.expect == suite.UNWRITTEN_READ:
                self.assertIsInstance(result.error,
                                    agreement_ref.adder_ref_sim.UnwrittenRead, repr(run_))
            else:
                self.assertIsNone(result.error, f"{run_}: {result.error}")

    def test_the_records_rows_hold_for_the_simulator(self):
        for run_ in agreement_ref.LOADED.runs():
            result = agreement_ref.simulate(run_)
            if run_.expect != suite.UNWRITTEN_READ:
                problem = compare.check_rows(result.rows, run_.rows, str(run_))
                self.assertIsNone(problem, problem)

    def test_the_suite_fetches_every_opcode(self):
        opcodes = set()
        for run_ in agreement_ref.LOADED.runs():
            opcodes |= agreement_ref.simulate(run_).opcodes
        self.assertEqual(sorted(set(range(256)) - opcodes), [])

    def test_the_committed_adder_ref_traces_reproduce(self):
        status, reasons, rows = traces.verify(agreement_ref.TRACES, agreement_ref.TRACES,
                                              agreement_ref.LOADED.add)
        self.assertEqual((status, rows), ("PASS", 231), reasons)

    def test_the_simulator_reproduces_the_product_traces_for_shared_programs(self):
        """The 23 canonical programs run identically on both simulators: the
        adder-ref simulator's traces equal the product's committed ones."""
        rows = 0
        for name in agreement_ref.LOADED.shared:
            committed = traces.read(traces.path(suite.TRACES, name, "sim"))
            fresh = traces.record and agreement_ref.sim_records(
                agreement_ref.LOADED.program(name))
            self.assertEqual(len(committed["runs"]), len(fresh), name)
            for old, new in zip(committed["runs"], fresh):
                self.assertEqual(old["image_sha256"], new["image_sha256"], name)
                verdict, problem = traces.between(old, new, name)
                self.assertIsNone(problem, problem)
                if new["outcome"] == "agree":
                    self.assertTrue(verdict.ok, verdict.reason)
                rows += traces.compared_rows(new)
        self.assertEqual(rows, 1955)

    def test_the_add_traces_differ_from_the_product_simulator(self):
        """Negative control: on an ADD program the product's cycle
        reference (SHL) is not the baseline's."""
        run_ = agreement_ref.LOADED.program("add_admission").runs[0]
        ref = agreement_ref.simulate(run_)
        cpu = adderless_sim.Cpu(run_.image(), run_.schedule.env())
        rows = [cpu.step() for _ in range(run_.cycles)]
        self.assertFalse(compare.compare(ref.rows, rows, "add_admission").ok)


class Workloads(unittest.TestCase):
    def test_every_variant_agrees_on_the_result(self):
        for row in workloads.results():
            ref = row["runs"]["adder-ref"]
            for v, rec in row["runs"].items():
                self.assertEqual((rec["outputs"], rec["a"], rec["z"]),
                                 (ref["outputs"], ref["a"], ref["z"]),
                                 f"{row['workload']}/{row['case']}/{v}")

    def test_bytes_and_cycles_written_from_the_isa_tables(self):
        got = {(r["workload"], r["case"], v): (rec["bytes"], rec["cycles"])
               for r in workloads.results() for v, rec in r["runs"].items()}
        want = {
            ("poll", "fixed", "adder-ref"): (6, 12),
            ("poll", "fixed", "adderless"): (6, 12),
            ("incr5", "zero", "adder-ref"): (5, 7),
            ("incr5", "nonzero", "adder-ref"): (5, 7),
            ("incr5", "wraps", "adder-ref"): (5, 7),
            ("incr5", "zero", "adderless-inc"): (9, 31),
            ("incr5", "wraps", "adderless-inc"): (9, 31),
            ("incr5", "zero", "adderless-carry"): (15, 17),
            ("incr5", "wraps", "adderless-carry"): (15, 94),
            ("byte_sum4", "no wrap", "adder-ref"): (11, 16),
            ("sum1to10", "fixed", "adder-ref"): (12, 67),
            ("dr0006_cases", "fixed", "adder-ref"): (24, 28),
            ("dr0006_cases", "fixed", "adderless-inc"): (16, 20),
            ("dr0006_cases", "fixed", "adder-ref-inc"): (16, 20),
        }
        for key, value in want.items():
            self.assertEqual(got[key], value, key)

    def test_fixed_increments_use_identical_source_and_flags(self):
        workload = next(w for w in workloads.WORKLOADS if w["name"] == "dr0006_cases")
        self.assertEqual(workload["source"]["adderless-inc"], workload["source"]["adder-ref-inc"])
        row = next(r for r in workloads.results() if r["workload"] == "dr0006_cases")
        for key in ("outputs", "a", "z", "c", "bytes", "cycles"):
            self.assertEqual(row["runs"]["adderless-inc"][key], row["runs"]["adder-ref-inc"][key])

    def test_the_control_workload_is_identical_on_both_cores(self):
        row = [r for r in workloads.results() if r["workload"] == "poll"][0]
        runs = list(row["runs"].values())
        self.assertEqual(runs[0]["bytes"], runs[1]["bytes"])
        self.assertEqual(runs[0]["cycles"], runs[1]["cycles"])

    def test_the_carry_flag_is_not_part_of_the_result(self):
        row = [r for r in workloads.results()
               if r["workload"] == "incr5" and r["case"] == "wraps"][0]
        self.assertEqual(row["runs"]["adder-ref"]["c"], 1)
        self.assertEqual(row["runs"]["adderless-inc"]["c"], 0)

    def test_wrong_output_or_missing_last_out_blocks_measurement(self):
        for old, new, reason in (("MOV  R0,#5", "MOV  R0,#4", "result .* expected"),
                                 ("OUT  #0", "forever: JMP forever", "reached 0 of 1 OUTs")):
            with self.subTest(reason=reason):
                workload = copy.deepcopy(next(w for w in workloads.WORKLOADS
                                              if w["name"] == "incr5"))
                source = workload["source"]["adderless-inc"]
                workload["source"]["adderless-inc"] = source.replace(old, new)
                with patch.object(workloads, "WORKLOADS", [workload]):
                    with self.assertRaisesRegex(ValueError, reason):
                        workloads.results()

    def test_sum1to10_checks_the_loop_termination_flag(self):
        row = next(r for r in workloads.results() if r["workload"] == "sum1to10")
        self.assertEqual({(r["a"], r["z"]) for r in row["runs"].values()}, {(55, 1)})
        workload = next(w for w in workloads.WORKLOADS if w["name"] == "sum1to10")
        bad_z = dict(row["runs"]["adder-ref"], z=0)
        with patch.object(workloads, "WORKLOADS", [workload]), \
                patch.object(workloads, "measure", return_value=bad_z):
            with self.assertRaisesRegex(ValueError, r"sum1to10/fixed: .* expected .*'z': 1"):
                workloads.results()

    def test_delta_sign_and_percent(self):
        d = workloads.delta({"cycles": 10}, {"cycles": 12}, "cycles")
        self.assertEqual((d["delta"], d["percent"]), (2, 20.0))
        self.assertIsNone(workloads.delta({"cycles": 0}, {"cycles": 3}, "cycles")["percent"])


class FlowVerdicts(unittest.TestCase):
    """flow/flow_compare.py's decisions on hand-built reports."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "flow_compare", os.path.join(REPO, "flow", "flow_compare.py"))
        cls.fc = importlib.util.module_from_spec(spec)
        sys.modules["flow_compare"] = cls.fc
        spec.loader.exec_module(cls.fc)

    def noadder(self, exit_, cells=None, carries=0, prem=None, failures=None, unlocated=()):
        carries_ = [{"verdict": "two-word carry", "gate": f"_{i}_", "cell": "c",
                     "net": f"n{i}", "sources": ["a[1]", "r6[1]", "a[0]", "r6[0]"],
                     "bit": 1, "carry_bit": 0, "words": ["a", "r6"]}
                    for i in range(carries)]
        rep = {"verdict": "fail" if exit_ else "pass", "cells": cells or {},
               "premapping": {"failures": prem or []},
               "carry_signatures": carries_ + list(unlocated), "excluded_signatures": 0,
               "cones": [{"class": "step"}], "incomplete": [],
               "failures": failures or [f"two-word carry at n{i}" for i in range(carries)]}
        return self.fc.noadder_record({"report": rep, "exit": exit_}, self.name)

    def test_the_product_passes_and_the_baseline_is_rejected(self):
        self.name = "adderless"
        self.assertEqual(self.noadder(0)[1:], ("PASS", []))
        self.name = "adder-ref"
        summary, status, reasons = self.noadder(1, carries=7)
        self.assertEqual((status, reasons), ("PASS", []))
        self.assertEqual(summary["two_word_carries"], 7)
        self.assertEqual(summary["carry_witnesses"][0]["sources"],
                         ["a[1]", "r6[1]", "a[0]", "r6[0]"])
        s, st, r = self.noadder(1, cells={"gf180mcu_fd_sc_mcu7t5v0__addf_1": 7},
                                failures=["adder cell gf180mcu_fd_sc_mcu7t5v0__addf_1 (instance _1_)"])
        self.assertEqual((st, s["adder_cells"]), ("PASS", {"gf180mcu_fd_sc_mcu7t5v0__addf_1": 7}))

    def test_an_unrejected_or_unrunnable_baseline_is_not_a_measurement(self):
        self.name = "adder-ref"
        self.assertEqual(self.noadder(0)[1], "FAIL")
        self.assertEqual(self.noadder(1, failures=["unclassified cone: x.D"])[1], "FAIL")
        self.assertEqual(self.noadder(1, prem=["elaborated cell $add"])[1], "FAIL")
        self.assertEqual(self.noadder(1, cells={"lib__addf_1": 1})[1], "FAIL")
        self.assertEqual(self.noadder(2, failures=["could not run: budget"])[1], "BLOCKED")
        self.name = "adderless"
        self.assertEqual(self.noadder(1, carries=1)[1], "FAIL")

    def test_unlocated_carry_signatures_remain_diagnostics(self):
        unknown = {"verdict": "two-word carry", "gate": "g", "cell": "c",
                   "net": "s", "sources": ["a[1]", "r0[1]", "a[0]", "unknown"],
                   "bit": 1, "words": ["a", "r0"], "reason": "carry position unknown"}
        reasons = ["two-word carry at s"]
        for name, verdict in (("adderless", "FAIL"), ("adder-ref", "PASS")):
            self.name = name
            summary, status, _ = self.noadder(1, carries=1, failures=reasons,
                                              unlocated=[unknown])
            self.assertEqual(status, verdict)
            self.assertEqual(summary["two_word_carries"], 2)
            self.assertEqual(summary["unlocated_carry_signatures"], [unknown])
            self.assertEqual(len(summary["carry_witnesses"]), 1)
        summary, status, reasons = self.noadder(1, failures=reasons, unlocated=[unknown])
        self.assertEqual(status, "FAIL")
        self.assertFalse(summary["carry_witnesses"])
        self.assertIn("no mapped ADD witness", reasons[0])

    def test_an_elaboration_failure_alone_does_not_prove_add(self):
        fixtures = Path(REPO, "tools/no_adder")
        design = json.loads((fixtures / "elaborated/incrementer.json").read_text())
        design["modules"]["incrementer"]["cells"]["u"] = {"type": "unrelated_black_box"}
        with tempfile.TemporaryDirectory() as tmp:
            elab = Path(tmp, "elab.json")
            elab.write_text(json.dumps(design))
            out = Path(tmp, "out.json")
            code = self.fc.noadder.main(["--netlist", str(fixtures / "netlists/incrementer.v"),
                                         "--elaborated", str(elab), "--out", str(out)])
            result = {"exit": code, "report": json.loads(out.read_text())}
        summary, status, _ = self.fc.noadder_record(result, "adder-ref")
        self.assertEqual(status, "FAIL")
        self.assertEqual(summary["two_word_carries"], 0)
        self.assertIn("unrelated_black_box", summary["premapping"]["failures"][0])

    def report(self, module, control=False):
        return {"status": "fail" if control else "pass", "tests": [
            {"name": n, "status": "failed" if control and n in self.fc.ADD_EXPECTING else "passed"}
            for n in sorted(self.fc.expected_tests(module))]}

    def test_control_requires_exactly_the_add_tests_to_fail(self):
        report = self.report("test_adder_ref_cpu", control=True)
        self.assertEqual(self.fc.control_verdict(report)[0], "PASS")
        filtered = dict(report, tests=[t for t in report["tests"] if t["status"] == "failed"])
        self.assertEqual(self.fc.control_verdict(filtered)[0], "FAIL")
        next(t for t in report["tests"] if t["name"] == "add_carries_propagate")["status"] = "passed"
        status, reasons = self.fc.control_verdict(report)
        self.assertEqual(status, "FAIL")
        self.assertIn("add_carries_propagate", reasons[0])
        self.assertEqual(self.fc.control_verdict({"tests": []})[0], "BLOCKED")

    def test_every_suite_requires_each_test_once_and_passing(self):
        for module, total in (("test_cpu", 35), ("test_agreement", 26),
                              ("test_adder_ref_cpu", 41), ("test_adder_ref_agreement", 32)):
            with self.subTest(module=module):
                report = self.report(module)
                self.assertEqual(len(report["tests"]), total)
                self.assertEqual(self.fc.suite_verdict(report, module)[0], "PASS")
                missing = report["tests"].pop()
                self.assertEqual(self.fc.suite_verdict(report, module)[0], "FAIL")
                report["tests"].append(report["tests"][0])
                self.assertEqual(self.fc.suite_verdict(report, module)[0], "FAIL")
                report["tests"][-1] = dict(missing, status="skipped")
                self.assertEqual(self.fc.suite_verdict(report, module)[0], "FAIL")
                report["tests"][-1] = dict(missing, name="unexpected")
                self.assertEqual(self.fc.suite_verdict(report, module)[0], "FAIL")

    def test_synthesis_requests_must_share_settings(self):
        docs = self.fc.synthesis_requests()
        for key, value in (("pdk", {"cell_library": self.fc.fc.LIB, "corner": "ss_125C_4v50"}),
                           ("latch_map", {})):
            changed = dict(docs["adder-ref"], **{key: value})
            with patch.object(Path, "read_text", side_effect=[
                    json.dumps(docs["adderless"]), json.dumps(changed)]):
                with self.assertRaises(ValueError):
                    self.fc.synthesis_requests()

    def test_synth_gate_lifts_only_the_adder_exclusion(self):
        resp = {"status": "ok", "structural": {"has_critical": False},
                "netlist_sha256": "abc", "instance_counts_by_type": {},
                "provenance": {"pdk": {"name": "gf180mcuC", "version": "test"},
                               "deck": {"name": f"{self.fc.fc.LIB}__{self.fc.NOMINAL}",
                                        "content_hash": "abc"}},
                "cell_exclusions": {"effective": [], "requested": []}}
        s = {"report": resp, "sha": "abc", "request_sha": "r"}
        good = copy.deepcopy(resp)
        good["cell_exclusions"] = {"effective": ["gf180mcu_fd_sc_mcu7t5v0__addf_*",
                                                 "gf180mcu_fd_sc_mcu7t5v0__addh_*"],
                                   "requested": ["gf180mcu_fd_sc_mcu7t5v0__addf_*",
                                                 "gf180mcu_fd_sc_mcu7t5v0__addh_*"]}
        good["provenance"]["pdk"].update(source="PDK_ROOT environment variable",
                                          ambiguous_sources=["search root: ~/.ciel"])
        summary, reasons = self.fc.synth_record("adderless", dict(s, report=good),
                                                {"x": 1.0}, "abc")
        self.assertEqual(reasons, [])
        self.assertEqual(summary["pdk"], resp["provenance"]["pdk"])
        self.assertEqual(summary["adder_cells"], {})
        self.name = "adder-ref"
        summary, reasons = self.fc.synth_record("adder-ref", dict(s, report=good), {"x": 1.0}, "abc")
        self.assertTrue(reasons and "effective cell exclusions" in reasons[0])
        bad = copy.deepcopy(resp)
        bad["cell_exclusions"] = {"effective": [], "requested": ["gf180mcu_fd_sc_mcu7t5v0__addf_*"]}
        self.assertTrue(self.fc.synth_record("adder-ref", dict(s, report=bad), {"x": 1.0}, "abc")[1])

        for key, value in (("name", f"{self.fc.fc.LIB}__ss_125C_4v50"),
                           ("content_hash", "other")):
            bad = copy.deepcopy(resp)
            bad["provenance"]["deck"][key] = value
            _, reasons = self.fc.synth_record("adder-ref", dict(s, report=bad), {}, "abc")
            self.assertIn("unexpected synthesis deck", reasons[0])

    def test_summaries_are_signed_and_relative_to_the_reference(self):
        rec = {"adderless": {"synth": {"instance_count": 1000, "cell_area_summed_um2": 30000.0,
                                       "abc_timing": {"critical_path_ps": 4878.91}},
                             "hold": {"instance_count": 1100, "cell_area_summed_um2": 33000.0},
                             "sta-max": {"corners": [{"corner": "tt_025C_5v00", "fmax_mhz": 11.0,
                                                       "estimated_power_mw": 2.5, "worst_hold_slack_ns": 0.3,
                                                       "worst_setup_path": {"startpoint": "a", "endpoint": "b", "slack_ns": 0.0}},
                                                      {"corner": "ss_n40C_4v50", "fmax_mhz": 10.0,
                                                       "estimated_power_mw": 1.9, "worst_hold_slack_ns": 0.5,
                                                       "worst_setup_path": {"startpoint": "c", "endpoint": "d", "slack_ns": 0.0}}]},
                             "sta-min": {"corners": [{"corner": "tt_025C_5v00", "fmax_mhz": 11.2,
                                                       "estimated_power_mw": 2.4, "worst_hold_slack_ns": 0.3,
                                                       "worst_setup_path": {"startpoint": "a", "endpoint": "b", "slack_ns": 0.0}},
                                                      {"corner": "ss_n40C_4v50", "fmax_mhz": 10.1,
                                                       "estimated_power_mw": 1.8, "worst_hold_slack_ns": 0.5,
                                                       "worst_setup_path": {"startpoint": "c", "endpoint": "d", "slack_ns": 0.0}}]}},
               "adder-ref": {"synth": {"instance_count": 1250, "cell_area_summed_um2": 40000.0,
                                       "abc_timing": {"critical_path_ps": 5327.92}},
                             "hold": {"instance_count": 1300, "cell_area_summed_um2": 42000.0},
                             "sta-max": {"corners": [{"corner": "tt_025C_5v00", "fmax_mhz": 10.5,
                                                       "estimated_power_mw": 3.0, "worst_hold_slack_ns": 0.2,
                                                       "worst_setup_path": {"startpoint": "a", "endpoint": "e", "slack_ns": 0.0}},
                                                      {"corner": "ss_n40C_4v50", "fmax_mhz": 9.5,
                                                       "estimated_power_mw": 2.2, "worst_hold_slack_ns": 0.4,
                                                       "worst_setup_path": {"startpoint": "c", "endpoint": "f", "slack_ns": 0.0}}]},
                             "sta-min": {"corners": [{"corner": "tt_025C_5v00", "fmax_mhz": 10.6,
                                                       "estimated_power_mw": 2.9, "worst_hold_slack_ns": 0.2,
                                                       "worst_setup_path": {"startpoint": "a", "endpoint": "e", "slack_ns": 0.0}},
                                                      {"corner": "ss_n40C_4v50", "fmax_mhz": 9.6,
                                                       "estimated_power_mw": 2.1, "worst_hold_slack_ns": 0.4,
                                                       "worst_setup_path": {"startpoint": "c", "endpoint": "f", "slack_ns": 0.0}}]}}}
        s = self.fc.summarize(rec)
        self.assertEqual(s["cells_synth"]["delta"], -250)
        self.assertEqual(s["cells_synth"]["percent"], -20.0)
        self.assertEqual(s["area_um2_hold"]["delta"], -9000.0)
        self.assertEqual(s["fmax_estimate"]["adderless"]["view"], "ss_n40C_4v50")
        self.assertNotIn("endpoint_path", s["fmax_estimate"]["adderless"])
        self.assertEqual(s["fmax_estimate"]["adderless"]["electrical"], "sta-max")
        self.assertEqual(s["fmax_estimate"]["fmax_mhz"]["delta"], 0.5)
        self.assertEqual(s["power_mw_nominal_max_load"]["percent"], -16.7)
        self.assertAlmostEqual(s["abc_critical_path_ps"]["delta"], -449.01)

    def fake_record(self):
        def corner(name, fmax, power):
            return {"corner": name, "fmax_mhz": fmax, "estimated_power_mw": power,
                    "power_basis": {"activity_source": "engine_default"},
                    "worst_hold_slack_ns": 0.3, "worst_slack_ns": 0.0,
                    "worst_setup_path": {"startpoint": "a", "endpoint": "b", "slack_ns": 0.0},
                    "worst_hold_path": {"startpoint": "a", "endpoint": "b", "slack_ns": 0.3}}
        corners = [corner("ss_n40C_4v50", 10.0, 1.9), corner("tt_025C_5v00", 11.0, 2.5)]
        rec = {"tool_versions": {"klt": "klt 0.9.2"}, "steps": {}}
        for v, sign in (("adderless", 0), ("adder-ref", 1)):
            info = {"tests": {m: self.fc.tests_of(self.report(m))
                              for m, _ in self.fc.VARIANTS[v]["rtl_tests"]},
                    "rows" if not sign else "shared_rows": 2000, "add_rows": 231}
            rec[v] = {
                "synth": {"core_sha256": "abcdef" * 8, "netlist_sha256": "1" * 64,
                          "request": f"flow/request-{v}.json", "request_sha256": "2" * 64,
                          "pdk": {"name": "gf180mcuC"}, "instance_count": 1000 + 250 * sign,
                          "cell_area_summed_um2": 30000.0 + 10000.0 * sign,
                          "abc_timing": {"critical_path_ps": 4878.91 + 449.01 * sign}},
                "hold": {"netlist_sha256": "3" * 64, "reasons": [],
                         "instance_count": 1100 + 200 * sign,
                         "cell_area_summed_um2": 33000.0 + 9000.0 * sign},
                "noadder": {"verdict": "pass" if not sign else "fail", "exit": sign,
                            "adder_cell_instances": [],
                            "carry_witnesses": [{"gate": "g", "net": "x", "sources":
                                                 ["a[1]", "r6[1]", "a[0]", "r6[0]"]}] if sign else [],
                            "two_word_carries": 7 * sign, "cone_ends": 609,
                            "adder_cells": {}, "premapping": {"failures": ["elaborated cell $add"]} if sign else {"failures": []},
                            "failures_first": ["two-word carry at x (gate g): a[1] ^ r6[1] ^ (a[0] & r6[0])"] if sign else []},
                "sim-rtl": info, "sim": copy.deepcopy(info),
                "sta-max": {"corners": corners, "reasons": [], "label": "sta-max"},
                "sta-min": {"corners": corners, "label": "sta-min",
                            "reasons": ["ff_n40C_5v50: worst_hold_path slack -0.002 ns"]},
            }
        rec["adder-ref"]["control"] = {
            "tests": self.fc.tests_of(self.report("test_adder_ref_cpu", control=True))}
        rec["workloads"] = {"results": workloads.results()}
        rec["summary"] = self.fc.summarize(rec)
        rec["steps"] = {f"{v}/{step}": {"verdict": "PASS"} for v in self.fc.ORDER
                        for step in ("synth", "hold", "noadder", "sim-rtl", "sim", "sta-max", "sta-min")}
        rec["steps"]["adder-ref/control"] = {"verdict": "PASS"}
        rec["steps"]["workloads"] = {"verdict": "PASS"}
        rec["steps"]["adderless/sta-min"] = {"verdict": "FAIL"}
        return rec

    def test_markdown_reports_pre_layout_estimates_and_program_deltas(self):
        text = self.fc.markdown(self.fake_record())
        self.assertIn("These are pre-layout estimates", text)
        self.assertIn("An STA fmax is not a demonstrated clock", text)
        self.assertIn("| Cells, as synthesized | 1000 | 1250 | -250 | -20.0 |", text)
        self.assertIn("4878.91 ps vs 5327.92 ps: -449.01 ps (-8.4%)", text)
        self.assertIn("8 ADD tests fail, 33 shared tests pass", text)
        self.assertIn("conditional signature `a[1] ^ r6[1] ^ (a[0] & r6[0])`", text)
        self.assertIn("pattern allows inversions", text)
        self.assertNotIn("computes `a[1]", text)
        self.assertIn("`DEC R6` sets Z", text)
        self.assertIn("41 directed, 32 agreement tests pass", text)
        self.assertNotIn("C=", text)
        self.assertNotIn("IN opcode", text)
        self.assertIn("fixed 100 ns period", text)
        self.assertIn("| dr0006_cases (fixed) | adder-ref-inc | 16 |", text)
        self.assertIn("ff_n40C_5v50: worst_hold_path slack -0.002 ns", text)
        self.assertIn("- adderless sta-min: ff_n40C_5v50: worst_hold_path slack -0.002 ns", text)
        self.assertIn("- adder-ref sta-min: ff_n40C_5v50: worst_hold_path slack -0.002 ns", text)
        self.assertIn("| dr0006_cases (fixed) | adderless-inc | 16 | -8 (-33.3%) | 20 | -8 (-28.6%) |", text)

    def test_missing_estimates_block_summary(self):
        for i, metric in ((1, "estimated_power_mw"), (0, "fmax_mhz")):
            rec = self.fake_record()
            rec["adder-ref"]["sta-max"]["corners"][i][metric] = None
            with self.assertRaisesRegex(ValueError, metric):
                self.fc.summarize(rec)

    def test_publication_preserves_both_files_until_complete(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record, table = root / "rec.json", root / "table.md"
            rec = self.fake_record()
            with patch.multiple(self.fc, REPO=root, RECORD=record, TABLE=table):
                self.assertEqual(self.fc.finish(rec, True), 1)
                before = record.read_text(), table.read_text()
                self.assertEqual(self.fc.markdown(json.loads(before[0])), before[1])
                self.assertEqual(self.fc.finish(rec, False), 1)
                for status in ("BLOCKED", "PASS"):
                    broken = copy.deepcopy(rec)
                    del broken["workloads"]
                    broken["steps"]["workloads"]["verdict"] = status
                    self.assertEqual(self.fc.finish(broken, True), 2)
                    self.assertEqual((record.read_text(), table.read_text()), before)
                broken = copy.deepcopy(rec)
                broken["workloads"]["results"] = []
                self.assertEqual(self.fc.finish(broken, True), 2)
                self.assertEqual((record.read_text(), table.read_text()), before)
                broken = copy.deepcopy(rec)
                broken["steps"]["adder-ref/control"]["verdict"] = "FAIL"
                self.assertEqual(self.fc.finish(broken, True), 1)
                self.assertEqual((record.read_text(), table.read_text()), before)
                self.assertTrue((root / self.fc.BUILD / "blocked.json").is_file())

    def test_a_missing_sta_engine_version_is_not_drift(self):
        def record(version):
            return json.dumps({"tool_versions": {"openroad": "26Q3"},
                               "adderless": {"sta-max": {"engine_version": version}}})

        with tempfile.TemporaryDirectory() as tmp:
            path, table = Path(tmp, "rec.json"), Path(tmp, "table.md")
            table.write_text("table")
            with patch.multiple(self.fc, RECORD=path, TABLE=table), \
                    contextlib.redirect_stdout(io.StringIO()):
                for committed, fresh, rank in ((None, "26Q3", 0), ("26Q3", None, 0),
                                               (None, "24Q1", 1)):
                    path.write_text(record(committed))
                    self.assertEqual(self.fc.check(record(fresh), "table", 0), rank)

    def test_failed_second_replace_restores_the_table(self):
        with tempfile.TemporaryDirectory() as tmp:
            record, table = Path(tmp, "rec.json"), Path(tmp, "table.md")
            record.write_text("old record")
            table.write_text("old table")
            replace = Path.replace

            def fail_record(source, dest):
                if dest == record:
                    raise OSError("cannot replace record")
                return replace(source, dest)

            with patch.multiple(self.fc, RECORD=record, TABLE=table), \
                    patch.object(Path, "replace", fail_record):
                with self.assertRaises(OSError):
                    self.fc.publish("new record", "new table")
            self.assertEqual(record.read_text(), "old record")
            self.assertEqual(table.read_text(), "old table")

    def test_comparison_commands_wait_for_publication(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            record, table = root / "rec.json", root / "table.md"
            record.write_text('{"build": "old"}')
            table.write_text("old")
            first_table_published, resume = Event(), Event()
            waiting = Queue()
            flock, replace = self.fc.fcntl.flock, Path.replace

            def observe_lock(fd, mode):
                try:
                    flock(fd, mode | self.fc.fcntl.LOCK_NB)
                except BlockingIOError:
                    waiting.put(True)
                    flock(fd, mode)

            def pause_first_writer(source, dest):
                if dest == record and json.loads(source.read_text())["build"] == "A":
                    first_table_published.set()
                    if not resume.wait(10):
                        raise TimeoutError("first writer was never resumed")
                return replace(source, dest)

            def compare(venv, write):
                if write:
                    build = "A" if venv.name == "writer-a" else "B"
                    self.fc.publish(json.dumps({"build": build}), build)
                    return 0
                committed = record.read_text()
                return self.fc.check(committed, json.loads(committed)["build"], 0)

            with patch.multiple(self.fc, REPO=root, RECORD=record, TABLE=table,
                                run_comparison=compare, markdown=lambda rec: rec["build"]), \
                    patch.object(self.fc.fcntl, "flock", observe_lock), \
                    patch.object(Path, "replace", pause_first_writer), \
                    ThreadPoolExecutor(max_workers=4) as pool:
                first = pool.submit(self.fc.main, ["--write", "--venv", "writer-a"])
                try:
                    self.assertTrue(first_table_published.wait(5))
                    others = [pool.submit(self.fc.main, args)
                              for args in (["--write"], [], ["--table-only"])]
                    for _ in others:
                        waiting.get(timeout=5)
                    self.assertEqual(json.loads(record.read_text())["build"], "old")
                    self.assertEqual(table.read_text(), "A")
                finally:
                    resume.set()
                self.assertEqual(first.result(timeout=5), 0)
                for other in others:
                    self.assertEqual(other.result(timeout=5), 0)
            self.assertEqual(json.loads(record.read_text())["build"], "B")
            self.assertEqual(table.read_text(), "B")

    def test_pdk_library_uses_resolved_assets_for_both_root_layouts(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            variant = root / self.fc.fc.PDK_VARIANT
            libs_ref = variant / "libs.ref"
            lib = self.fc.fc.LIB
            library = libs_ref / lib
            paths = [*(f"lib/{lib}__{corner}.lib" for corner in self.fc.fc.CORNERS),
                     f"lef/{lib}.lef", f"techlef/{lib}__nom.tlef",
                     "verilog/primitives.v", f"verilog/{lib}.v"]
            for path in paths:
                asset = library / path
                asset.parent.mkdir(parents=True, exist_ok=True)
                asset.touch()
            report = {"assets": {"libs_ref": str(libs_ref)}}
            for pdk_root in (root, variant):
                resolved = dict(report, root=str(pdk_root))
                with patch.object(self.fc.fc, "run", return_value=(resolved, 0, "")):
                    self.assertEqual(self.fc.pdk_library(Path("klt"), {}), library)
            (library / "verilog/primitives.v").unlink()
            with patch.object(self.fc.fc, "run", return_value=(report, 0, "")):
                with self.assertRaisesRegex(FileNotFoundError, "missing PDK asset"):
                    self.fc.pdk_library(Path("klt"), {})
            with patch.object(self.fc.fc, "run", return_value=({"assets": {}}, 0, "")):
                with self.assertRaisesRegex(ValueError, "libs_ref"):
                    self.fc.pdk_library(Path("klt"), {})

    def test_liberty_areas(self):
        with tempfile.TemporaryDirectory() as tmp:
            lib = Path(tmp, "lib")
            lib.mkdir()
            (lib / "gf180mcu_fd_sc_mcu7t5v0__tt_025C_5v00.lib").write_text(
                "library (x) {\n  cell (a_1) {\n    area : 10.5 ;\n  }\n"
                "  cell(b_2) {\n    area : 20.25 ;\n    ff () {}\n  }\n}\n")
            areas = self.fc.liberty_areas(Path(tmp))
            self.assertEqual(areas, {"a_1": 10.5, "b_2": 20.25})
            self.assertEqual(self.fc.area_of({"a_1": 3, "b_2": 1}, areas), 51.75)
            with self.assertRaises(ValueError):
                self.fc.area_of({"c_1": 1}, areas)

    def test_percent_of_a_zero_reference_is_undefined(self):
        self.assertEqual(self.fc._pct(3, 0), "n/a")
        self.assertEqual(self.fc._pct(1, 4), "+25.0%")


class FlowRequests(unittest.TestCase):
    """The comparison writes every cocotb request through the CPU flow's
    one writer, flow_cpu.fv_request (issue #99)."""

    @classmethod
    def setUpClass(cls):
        spec = importlib.util.spec_from_file_location(
            "flow_compare", os.path.join(REPO, "flow", "flow_compare.py"))
        cls.fc = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(cls.fc)

    def test_each_suite_hands_its_module_search_path_and_traces_to_the_writer(self):
        core, smap, pdk = Path("core.v"), Path("map.json"), Path("pdk/verilog")
        with tempfile.TemporaryDirectory() as tmp:
            sdir = Path(tmp)
            with patch.object(self.fc, "write_sim_traces"), \
                 patch.object(self.fc.fc, "fv_request",
                              wraps=self.fc.fc.fv_request) as writer, \
                 patch.object(self.fc, "cocotb", return_value=(None, "no engine")):
                status, _, _ = self.fc.simulate(None, {}, "adder-ref", core, pdk,
                                                sdir, smap)
        self.assertEqual(status, "BLOCKED")
        search = self.fc.REPO / "variants/adder_ref"
        self.assertEqual([(c.args, c.kwargs) for c in writer.call_args_list], [
            ((sdir / "request-test_adder_ref_cpu.json", core, smap, pdk),
             {"module": "test_adder_ref_cpu", "search": search, "traces": None}),
            ((sdir / "request-test_adder_ref_agreement.json", core, smap, pdk),
             {"module": "test_adder_ref_agreement", "search": search,
              "traces": sdir / "traces"})])


if __name__ == "__main__":
    unittest.main()

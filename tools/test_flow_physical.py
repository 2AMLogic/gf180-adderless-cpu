"""Exit-code contract tests for flow/flow_physical.py (issue #86).

Subprocess-driven and hermetic, modelled on tools/test_flow_exits.py:
each case points --venv at a scratch fake venv whose bin/klt answers
`--version`, `--help`, `pdk find` and the flow's subcommands with canned
klt-shaped reports and writes the artifacts a later step reads (the
synthesized netlist, the routed GDS, DEF and Verilog); a fake `openroad`
answers the hold-repair, extraction and timing scripts the runner writes,
and a fake `yosys` only reports a version.  No real klt, OpenROAD, PDK,
klayout or network is involved.  The committed cpu-synth/cpu-hold records
of the tree copy are rewritten to name the fake netlist, so the identity
gate passes there and its failure is its own case.

Covers: every step PASS and the evidence reproducing; a route that does
not complete (FAIL); a route that completes with routing DRC violations
(FAIL, listing them); a netlist that is not the committed hold repair
(FAIL); DRC violations (FAIL); an LVS power mismatch (FAIL); a skipped
tie check (BLOCKED); the supply control whose severed GDS still matches
(FAIL) and one whose LVS reaches no verdict (BLOCKED); a timing miss
(FAIL, recorded) and a view klt could not time (BLOCKED); a klt tool
failure in par with its downstream steps recorded as not reached; and a
pin that names a command the install lacks (BLOCKED before any step).
KltResultTests holds this runner and flow_smoke.py's to one reading of a
finished klt invocation.
CornerEvidenceTests replays the committed corner reports through
flow/corner_evidence.py: the PDK's installation time is not drift, and its
revision, its install digest and the timing are (issue #151).

Run: python3 tools/test_flow_physical.py
"""

import contextlib
import copy
import fcntl
import hashlib
import importlib.util
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

REPO = Path(__file__).resolve().parent.parent
with patch.object(sys, "path", [str(REPO / "flow"), *sys.path]):
    import flow_smoke
    from flow_physical import measurement_doc, run_klt

TREE_DIRS = ("flow", "layout", "rtl", "tools", "verification")

PROV = {"klt_version": "0.10.15.dev589+g1d6a1014936f", "klt_git_commit": "c0ffee",
        "klt_reinstall_spec": "klayout-tools @ git+https://github.com/2AMLogic/klayout-tools@1d6a1014936fddbfec7eaa828c49dd3ea37963bc",
        "pdk": {"name": "gf180mcuC", "source": "search root: ~/x"},
        "deck": {"name": "d", "content_hash": "sha256:deck"},
        "input": {"content_hash": "sha256:in", "role": "layout"}}

NETLIST = """module adderless_core (clk, rst_n, a, q, irq);
 input irq;
 wire irq_in, s1, s2;
 input clk;
 input rst_n;
 input a;
 output q;
 gf180mcu_fd_sc_mcu7t5v0__dffrnq_1 _0000_ ( .CK(clk), .D(a), .Q(q), .RN(rst_n) );
 gf180mcu_fd_sc_mcu7t5v0__buf_1 _irqbuf_ ( .I(irq), .Z(irq_in) );
 gf180mcu_fd_sc_mcu7t5v0__dffrnq_1 _s1_ ( .CLK(clk), .D(irq_in), .Q(s1), .RN(rst_n) );
 gf180mcu_fd_sc_mcu7t5v0__dffrnq_1 _s2_ ( .CLK(clk), .D(s1), .Q(s2), .RN(rst_n) );
""" + "".join(f""" gf180mcu_fd_sc_mcu7t5v0__dffrnq_1 _t{i}_ ( .CLK(clk), .D(a), .RN(rst_n) );
""" for i in range(8)) + """endmodule
"""
NET_SHA = hashlib.sha256(NETLIST.encode()).hexdigest()
DEF = """VERSION 5.8 ;
DESIGN adderless_core ;
UNITS DISTANCE MICRONS 2000 ;
DIEAREA ( 0 0 ) ( 482830 482830 ) ;
ROW ROW_0 GF018hv5v_mcu_sc7 8960 15680 N DO 415 BY 1 STEP 1120 0 ;
COMPONENTS 1 ;
END COMPONENTS
SPECIALNETS 2 ;
    - VDD ( PIN VDD )
      + NEW Metal4 8960 + SHAPE STRIPE ( 63840 22920 ) ( 63840 463160 )
      NEW Metal1 1200 + SHAPE FOLLOWPIN ( 8960 462560 ) ( 473760 462560 )
    - VSS ( PIN VSS )
      + NEW Metal4 8960 + SHAPE STRIPE ( 53760 15080 ) ( 53760 470400 ) ;
END SPECIALNETS
END DESIGN
"""

REPORTS = {
    "synthesize": {
        "status": "ok", "instance_count": 1,
        "instance_counts_by_type": {"gf180mcu_fd_sc_mcu7t5v0__dffrnq_1": 1},
        "structural": {"has_critical": False}, "netlist_sha256": NET_SHA,
        "netlist_path": {"path": "flow/build/synth-cpu/adderless_core_synth.v",
                         "scope": "repo"},
        "provenance": dict(PROV, input={"content_hash": "sha256:rtl",
                                        "role": "source"})},
    "place-and-route": {
        "status": "ok", "stage_reached": "route",
        "core_area_um2": 911.0, "die_area_um2": 2542.1, "utilization_pct": 70.5,
        "route_drc_violation_count": 0, "antenna_violation_count": 0,
        "congestion": {"completeness": {"unrouted_net_count": 0}},
        "power": {"pdn": True, "tapcell_master": "gf180mcu_fd_sc_mcu7t5v0__filltie",
                  "placed": {"tapcells": 14, "components": 100,
                             "def_path": {"path": "flow/build/par-cpu/x.def",
                                          "scope": "repo"}}},
        "def_path": {"path": "flow/build/par-cpu/adderless_core.def", "scope": "repo"},
        "provenance": dict(PROV, input={"content_hash": "sha256:" + NET_SHA,
                                        "role": "netlist"})},
    "drc": {
        "status": "clean", "violation_count": 0, "rule_counts": {},
        "violations": [], "coverage": {"nothing_checked": False,
                                       "rules_skipped": ["a.b.1"]},
        "file": {"path": "flow/build/par-cpu/adderless_core.gds", "scope": "repo"},
        "provenance": dict(PROV)},
    "lvs": {
        "status": "match", "power_connectivity": {"status": "match"},
        "layout": {"path": "flow/build/par-cpu/adderless_core.gds", "scope": "repo"},
        "reference": {"path": "flow/build/par-cpu/adderless_core.v", "scope": "repo"},
        "provenance": dict(PROV)},
    "erc": {
        "status": "clean", "erc_status": "clean", "erc_findings": [],
        "nets": [{"name": "VDD", "matched_islands": 1},
                 {"name": "VSS", "matched_islands": 1}],
        "erc_coverage": {"skipped": [], "missing_tie_checked": True},
        "file": {"path": "flow/build/par-cpu/adderless_core.gds", "scope": "repo"},
        "spec": "flow/request-erc-cpu.json",
        "provenance": dict(PROV)},
    "sta": {
        "status": "ok", "clock_mode": "propagated", "geometry_source": "routed",
        "def_path": {"path": "flow/build/par-cpu/adderless_core.def", "scope": "repo"},
        "spef_path": {"path": "flow/build/physical/adderless_core.spef", "scope": "repo"},
        "provenance": dict(PROV),
        "corners": [{"corner": c, "deck": {"name": c, "content_hash": "sha256:x"},
                     "spef_annotation": {"annotation_complete": True,
                                         "design_nets_annotated": 10,
                                         "design_nets_total": 10},
                     "constraint_completeness": {"status": "complete"},
                     "clock_propagation": {"clock_sinks": 1,
                                           "max_network_latency_ns": 0.1},
                     "worst_setup_path": {"status": "ok", "check_type": "setup",
                                          "startpoint": "_0000_/Q", "endpoint": "q",
                                          "slack_ns": 40.0},
                     "worst_hold_path": {"status": "ok", "check_type": "hold",
                                         "startpoint": "_0000_/Q", "endpoint": "_0000_/D",
                                         "slack_ns": 0.2}}
                    for c in ("ss_n40C_4v50", "ss_125C_4v50", "tt_025C_5v00",
                              "ff_n40C_5v50", "ff_125C_5v50")]},
}

FAKE_KLT = r'''#!/usr/bin/env python3
import json, os, shutil, sys
argv = sys.argv[1:]
def emit(report, code=0):
    print(json.dumps(report)); sys.exit(code)
scenario = os.environ.get("FLOW_TEST_SCENARIO", "clean")
if "--version" in argv:
    print("klt 0.10.15.dev589+g1d6a1014936f"); sys.exit(0)
if "--help" in argv:
    print("usage: klt [-h] [--version] <command> ...\n\npositional arguments:\n    "
          "drc\n    lvs\n    erc\n    synthesize\n    place-and-route\n    "
          "functional-verification\n    sta\n    pdk\n    stats\n    tap-distance\n\n")
    sys.exit(0)
cmd = argv[0]
with open(os.environ["FLOW_TEST_LOG"], "a") as fh:
    fh.write(cmd + "\n")
if cmd == "pdk":
    if scenario == "pdk_fails":
        sys.stderr.write(json.dumps({"schema_version": 1, "error": {"command": cmd, "message": "no PDK installed"}})); sys.exit(2)
    variant = os.path.join(os.environ["FLOW_TEST_TMP"], "gf180mcuC")
    emit({"root": variant, "assets": {"libs_ref": os.path.join(variant, "libs.ref")}})
report = json.loads(json.dumps(__REPORTS__[cmd]))
repo = os.environ["FLOW_TEST_REPO"]
def write(rel, text):
    path = os.path.join(repo, rel); os.makedirs(os.path.dirname(path), exist_ok=True)
    open(path, "w").write(text)
if cmd == "synthesize":
    if scenario == "synth_fails":
        sys.stderr.write(json.dumps({"schema_version": 1, "error": {"command": cmd, "message": "yosys died"}})); sys.exit(1)
    netlist = __NETLIST__ + ("// revised netlist\n" if scenario == "changed_netlist" else "")
    write("flow/build/synth-cpu/adderless_core_synth.v", netlist)
    write("flow/build/synth-cpu/synth_adderless_core.run.log", "log\n")
if cmd == "place-and-route":
    if scenario == "par_fails":
        write("flow/build/par-cpu/adderless_core.cts.def", __DEF__)
        write("flow/build/par-cpu/adderless_core_cts_metrics.json", '{"design__instance__count__stdcell": 1900}')
        write("flow/build/par-cpu/openroad-logs/abc/stdout.log",
              "[INFO DRT-0195] Start 0th optimization iteration.\n    Completing 100% with 373 violations.\n"
              "    Completing 100% with 29 violations.\n    Completing 100% with 40 violations.\n"
              "    Completing 100% with 29 violations.\n    Completing 100% with 29 violations.\n")
        sys.stderr.write(json.dumps({"schema_version": 1, "error": {"command": cmd, "message": "openroad 'route' stage failed: [ERROR DRT-0206] checkConnectivity error"}}))
        sys.exit(1)
    if scenario == "wrong_report_input":
        report["provenance"]["input"]["content_hash"] = "sha256:" + "f" * 64
    routed_def = __DEF__
    if scenario == "area_miss":
        routed_def = __DEF__.replace("DO 415 BY 1", "DO 2000 BY 150")
        report["core_area_um2"] = 658560.0
    if scenario == "area_disagrees":
        report["core_area_um2"] = 52838.5
    if scenario == "area_unread":
        del report["core_area_um2"]
    if scenario == "inputs_change":
        with open(os.path.join(os.environ["FLOW_TEST_TMP"], "gf180mcuC/libs.tech/klayout/tech/gf180mcu.map"), "a") as fh:
            fh.write("Metal4 NET 47 0\n")
    for name, text in (("adderless_core.gds", "gds"), ("adderless_core.def", routed_def),
                       ("adderless_core.v", __NETLIST__)):
        write("flow/build/par-cpu/" + name, text)
    if scenario == "par_violations":
        report.update({"route_drc_violation_count": 29, "congestion": {"completeness": {"unrouted_net_count": 2}}})
if cmd == "drc" and scenario == "drc_violations":
    report.update({"status": "violations", "violation_count": 2,
                   "rule_counts": {"metal1.short.1": 2},
                   "violations": [{"rule": "metal1.short.1"}, {"rule": "metal1.short.1"}]})
    emit(report, 3)
if cmd == "lvs":
    control = "control" in argv[1]
    if scenario == "lvs_mismatch" and not control:
        report["status"], report["power_connectivity"] = "mismatch", {"status": "mismatch"}
    if control:
        if scenario == "control_unchecked":
            report["power_connectivity"] = {"status": "unchecked"}
        elif scenario != "control_not_failing":
            report["power_connectivity"] = {"status": "mismatch", "findings": [
                {"severity": "error", "rule": ("power.unconnected_pin" if scenario == "control_open"
                                               else "power.inconsistent_pin_net"),
                 "pin": "VSS" if scenario == "control_wrong_net" else "VDD"}]}
if cmd == "erc" and scenario == "erc_tie_skipped":
    report["erc_status"] = "clean_partial"
    report["erc_coverage"] = {"skipped": [{"id": "erc.missing_tie:[\"nwell_tie\"]",
                                           "reason": "degenerate_tap_declaration"}],
                              "missing_tie_checked": False}
if cmd == "erc" and scenario == "erc_supply_short":
    report.update({"status": "violations", "erc_status": "violations",
                   "erc_findings": [{"rule": "erc.supply_short", "severity": "error"}]})
    emit(report, 3)
if cmd == "sta" and scenario == "sta_error":
    sys.stderr.write(json.dumps({"schema_version": 1, "error": {"command": cmd, "message": "OpenROAD failed"}}))
    sys.exit(1)
if cmd == "sta" and scenario == "timing_incomplete":
    report["corners"][0]["constraint_completeness"] = {"status": "incomplete"}
if cmd == "sta" and scenario.startswith("irq_open"):
    sample = ["_s1_/D"] if scenario != "irq_open_other" else ["_s2_/D"]
    if scenario == "irq_open_extra":
        sample.append("_0000_/D")
    for corner in report["corners"]:
        corner["constraint_completeness"] = {
            "status": "incomplete",
            "unclocked_registers": {"status": "ok", "count": 0},
            "unconstrained_endpoints": {"status": "ok", "count": len(sample),
                                        "sample": sample, "truncated": False}}
if cmd == "sta" and scenario in ("no_clock_sinks", "no_clock_latency"):
    for corner in report["corners"]:
        corner["clock_propagation"] = ({"clock_sinks": 0, "max_network_latency_ns": None}
                                       if scenario == "no_clock_sinks" else None)
if cmd == "sta":
    from pathlib import Path
    req = Path(argv[1])
    view = json.loads(req.read_text())
    if "spef" in view:
        import hashlib
        used = (req.parent / view["spef"]).read_bytes()
        report["spef_content_hash"] = "sha256:" + hashlib.sha256(used).hexdigest()
        if scenario == "wrong_spef_hash":
            report["spef_content_hash"] = "sha256:" + "0" * 64
    if scenario == "rc_selective":
        model = (req.parent / view["spef"]).read_text().splitlines()[-1]
        irrelevant = {"MIN model": "worst_setup_path", "MAX model": "worst_hold_path"}[model]
        for corner in report["corners"]:
            corner[irrelevant]["slack_ns"] = -1
emit(report)
'''.replace("__REPORTS__", repr(REPORTS)).replace("__NETLIST__", repr(NETLIST)) \
   .replace("__DEF__", repr(DEF))

FAKE_OPENROAD = r'''#!/usr/bin/env python3
import os, re, shutil, sys
scenario = os.environ.get("FLOW_TEST_SCENARIO", "clean")
script = sys.argv[-1]
text = open(script).read()
if "write_verilog" in text:
    src = re.search(r"^read_verilog (.+)$", text, re.M)[1].strip()
    dst = re.search(r"^write_verilog (.+)$", text, re.M)[1].strip()
    shutil.copyfile(src, dst)
    print("=== HOLD BEFORE ===\nNo hold violations found\n=== HOLD AFTER ===\nNo hold violations found")
elif "write_spef" in text:
    if scenario == "extraction_fails":
        sys.stderr.write("[ERROR ODB-0390] order_wires failed: net net2, shorts to another term at wire point (284480 458520)\n")
        sys.exit(1)
    dst = re.search(r"^write_spef (.+)$", text, re.M)[1].strip()
    rules = re.search(r"^extract_parasitics -ext_model_file (.+)$", text, re.M)
    model = open(rules[1]).read() if rules else "nominal"
    if rules:
        bound = rules[1].split(".")[-1]
        assert f"__{bound}.tlef" in text, "extraction loaded the wrong tech LEF"
    # as OpenRCX: every extraction stamps its own date
    open(dst, "w").write(f'*DATE "{time.time_ns()}"\n{model}')
for m in re.finditer(r"^report_checks -path_delay (\w+)(.*?) -format json > (.+)$", text, re.M):
    mode, select, dst = m.group(1), m.group(2), m.group(3).strip()
    fall = "-fall_to" in select
    slack = -0.5e-9 if scenario == "timing_miss" and mode == "max" else 1.0e-9
    if scenario == "rc_selective":
        spef = re.search(r"^read_spef (.+)$", text, re.M)[1]
        model = open(spef).read().splitlines()[-1]
        bound = {"MIN model": "min", "MAX model": "max"}[model]
        assert f"__{bound}.tlef" in text, "clock-slew pass read the wrong SPEF"
        slack = 1.0e-9 if bound == mode else -1.0e-9
    endpoint = "data_oe" if fall else "q"
    pin = re.search(r"-to \[get_pins \{(\S+?)[ }]", select)
    if pin:
        endpoint = pin[1]
    elif "get_ports ack" in select:
        endpoint = "ack"
    check = {"path_type": mode, "startpoint": "_0000_/Q", "endpoint": endpoint,
             "slack": slack, "data_arrival_time": 2e-9, "required_time": 4.5e-9 if fall else 90e-9}
    if fall and scenario == "release_budget":
        check.update(data_arrival_time=12e-9, required_time=74.5e-9, slack=62.5e-9)
    if fall and scenario == "release_late":
        check.update(data_arrival_time=12e-9)
    missing = scenario == "no_ack_path" and "get_ports ack" in select
    open(dst, "w").write(json.dumps({"checks": [] if missing else [check]}))
'''.replace("import os, re, shutil, sys", "import json, os, re, shutil, sys, time")

FAKE_PYA = r'''import os
class _Stripe:
    # VDD stripe at x=31.92 um, width 4.48 um and length 220 um.
    left, right, bottom, top = 59360, 68320, 22920, 462920
    def bbox(self): return self
    def width(self): return self.right - self.left
    def height(self): return self.top - self.bottom
class _Shapes(list):
    def each(self): return iter(self)
    def erase(self, shape): self.remove(shape)
class _Cell:
    def __init__(self):
        self.metal4 = _Shapes([] if os.getenv("FLOW_TEST_SCENARIO") == "no_stripes"
                              else [_Stripe()])
    def shapes(self, layer): return self.metal4
class Layout:
    dbu = 0.0005
    def layer(self, info): return info
    def read(self, path): self.cell = _Cell()
    def top_cell(self): return self.cell
    def write(self, path, options):
        assert options.gds2_write_timestamps is False, "control GDS carries dates"
        with open(path, "w") as gds: gds.write(str(len(self.cell.metal4)))
class SaveLayoutOptions:
    gds2_write_timestamps = True
class LayerInfo:
    def __init__(self, a, b): self.a, self.b = a, b
'''

COMMANDS = ["pdk", "synthesize", "place-and-route", "drc", "lvs", "erc", "lvs",
            "sta", "sta", "sta", "sta"] + ["sta"] * 4


class FlowPhysicalExitCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="flow-physical-"))
        for d in TREE_DIRS:
            shutil.copytree(REPO / d, self.tmp / d,
                            ignore=shutil.ignore_patterns("build", ".klt", "__pycache__"))
        shutil.rmtree(self.tmp / "flow" / "build", ignore_errors=True)
        for step in ("synth", "hold"):
            path = self.tmp / "flow" / "evidence" / f"cpu-{step}.json"
            doc = json.loads(path.read_text())
            doc["netlist_sha256"] = NET_SHA
            path.write_text(json.dumps(doc))
        cones = [{"register": f"target[{i}]", "output": f"_t{i}_.D"} for i in range(8)]
        (self.tmp / "flow/evidence/cpu-noadder.json").write_text(
            json.dumps({"netlist_sha256": NET_SHA, "cones": cones}))
        layermap = self.tmp / "gf180mcuC/libs.tech/klayout/tech/gf180mcu.map"
        layermap.parent.mkdir(parents=True)
        layermap.write_text("Metal4 NET 46 0\n")
        venv = self.tmp / "venv"
        (venv / "bin").mkdir(parents=True)
        klt = venv / "bin" / "klt"
        klt.write_text(FAKE_KLT.replace("#!/usr/bin/env python3", f"#!{sys.executable}"),
                       encoding="utf-8")
        klt.chmod(0o755)
        self.simbin = self.tmp / "simbin"
        self.simbin.mkdir()
        for name, text in (("openroad", FAKE_OPENROAD),
                           ("yosys", "#!/bin/sh\necho 'Yosys 0.67+post fake'\n")):
            stub = self.simbin / name
            stub.write_text(text.replace("#!/usr/bin/env python3", f"#!{sys.executable}"),
                           encoding="utf-8")
            stub.chmod(0o755)
        (self.simbin / "pya.py").write_text(FAKE_PYA, encoding="utf-8")
        techlef = self.tmp / "gf180mcuC" / "libs.ref" / "gf180mcu_fd_sc_mcu7t5v0" / "techlef"
        techlef.mkdir(parents=True)
        (techlef / "gf180mcu_fd_sc_mcu7t5v0__nom.tlef").write_text(
            "SITE GF018hv5v_mcu_sc7\n  CLASS core ;\n  SIZE 0.56 BY 3.92 ;\n"
            "END GF018hv5v_mcu_sc7\n", encoding="utf-8")
        self.rules_dir = self.tmp / "gf180mcuC/libs.tech/librelane"
        self.rules_dir.mkdir(parents=True)
        for bound in ("min", "max"):
            (techlef / f"gf180mcu_fd_sc_mcu7t5v0__{bound}.tlef").write_text(bound)
            (self.rules_dir / f"rules.openrcx.gf180mcuC.{bound}").write_text(f"{bound.upper()} model")
        self.log = self.tmp / "calls.log"

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_flow(self, scenario="clean", *flags, engines=True, timeout=300):
        env = dict(os.environ)
        empty = self.tmp / "emptybin"
        empty.mkdir(exist_ok=True)
        env["PATH"] = str(self.simbin if engines else empty)
        env["PYTHONPATH"] = str(self.simbin)
        env["FLOW_TEST_SCENARIO"] = scenario
        env["FLOW_TEST_LOG"] = str(self.log)
        env["FLOW_TEST_TMP"] = str(self.tmp)
        env["FLOW_TEST_REPO"] = str(self.tmp)
        return subprocess.run(
            [sys.executable, "-B", str(self.tmp / "flow" / "flow_physical.py"),
             "--venv", str(venv_dir(self.tmp)), *flags],
            cwd=str(self.tmp), capture_output=True, text=True, env=env, timeout=timeout)

    def evidence(self, name):
        path = self.tmp / "flow" / "evidence" / {
            "control": "cpu-supply-control.json", "sta": "cpu-sta-extracted.json"}.get(
                name, f"cpu-{name}.json")
        return json.loads(path.read_text(encoding="utf-8"))

    def calls(self):
        return self.log.read_text(encoding="utf-8").split() if self.log.exists() else []

    def test_all_steps_pass_then_reproduce(self):
        p = self.run_flow("clean", "--write")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.log.unlink()
        p = self.run_flow()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.calls(), COMMANDS)
        self.assertIn("flow-physical: PASS", p.stdout)
        for step in ("par", "drc", "lvs", "erc", "control", "area", "sta"):
            rec = self.evidence(step)
            self.assertEqual(rec["flow"]["verdict"], "PASS", step)
            self.assertNotIn("/" + str(self.tmp), json.dumps(rec),
                             "evidence leaks the host path")
            self.assertEqual(rec["flow"]["netlist_sha256"], NET_SHA)
        self.assertEqual(self.evidence("par")["flow"]["gates"]["gate1_pdn"], True)
        self.assertEqual(self.evidence("lvs")["flow"]["gates"]["gate2_lvs"], True)
        self.assertEqual(self.evidence("erc")["flow"]["gates"]["gate3_erc"], True)
        self.assertEqual(self.evidence("erc")["spec"], "flow/request-erc-cpu.json")
        control = self.evidence("control")
        self.assertEqual(control["flow"]["gates"]["power_connectivity"], "mismatch")
        self.assertEqual(control["flow"]["deleted"]["deleted_vdd_straps"], 1)
        self.assertIn("VDD Metal4 straps", control["flow"]["control"])
        # klt resolves a request's paths against the request's directory
        req = self.tmp / "flow" / "build" / "physical" / "request-lvs-control.json"
        doc = json.loads(req.read_text())
        for rel in (doc["layout"]["file"], doc["layout"]["def_pins"],
                    doc["reference"]["netlist"]):
            self.assertTrue((req.parent / rel).exists(), rel)
        self.assertTrue(doc["layout"]["file"].endswith("control-no-vdd-straps.gds"))
        area = self.evidence("area")
        self.assertEqual(area["flow"]["gates"]["core_area_mm2"], 0.000911)
        self.assertTrue(area["flow"]["gates"]["establishes_achieved_area"])
        sta = self.evidence("sta")
        for condition in sta["rc_conditions"].values():
            self.assertEqual(len(condition["views"]), 4)
        self.assertEqual(sta["geometry_source"], "routed")
        self.assertEqual(sta["clock_mode"], "propagated")
        measurements = list((self.tmp / "measurements").glob("cpu-core-area-*.json"))
        self.assertEqual(len(measurements), 1)
        self.assertEqual(json.loads(measurements[0].read_text())["core_width_um"], 232.4)

    def test_area_miss_is_recorded_as_a_failure(self):
        p = self.run_flow("area_miss", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        area = self.evidence("area")
        self.assertEqual(area["flow"]["verdict"], "FAIL")
        self.assertTrue(any("target missed" in r for r in area["flow"]["reasons"]))
        self.assertFalse(area["flow"]["gates"]["within_fallback"])
        rec = json.loads(next((self.tmp / "measurements").glob("cpu-core-area-*.json")).read_text())
        self.assertFalse(rec["within_target"])

    def test_area_needs_a_klt_reading_that_confirms_the_outline(self):
        for scenario in ("area_disagrees", "area_unread"):
            p = self.run_flow(scenario, "--write")
            self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
            gates = self.evidence("area")["flow"]["gates"]
            self.assertFalse(gates["establishes_achieved_area"], scenario)
            self.assertEqual(gates["core_area_mm2"], 0.000911)
            self.assertIn("does not confirm the DEF outline", p.stdout)

    def test_an_erc_record_without_its_spec_path_is_drift(self):
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)
        path = self.tmp / "flow" / "evidence" / "cpu-erc.json"
        record = self.evidence("erc")
        del record["spec"]
        path.write_text(json.dumps(record), encoding="utf-8")
        p = self.run_flow()
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("erc: committed evidence FAILS to reproduce at /spec", p.stdout)

    def test_a_supply_short_fails_the_erc_gate(self):
        p = self.run_flow("erc_supply_short", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        flow = self.evidence("erc")["flow"]
        self.assertEqual((flow["verdict"], flow["gates"]["gate3_erc"]), ("FAIL", False))

    def test_inputs_changed_during_the_route_publish_nothing(self):
        before = self.evidence("par")
        p = self.run_flow("inputs_change", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("inputs changed during the run", p.stdout)
        self.assertEqual(self.evidence("par"), before)
        self.assertFalse((self.tmp / "flow/build/par-cpu/observation.json").exists())

    def test_cancelling_the_pre_layout_runner_stops_its_engines(self):
        ready, late = self.tmp / "started", self.tmp / "late.v"
        engine = ("import time; from pathlib import Path; "
                  f"Path({str(ready)!r}).touch(); time.sleep(2); Path({str(late)!r}).touch()")
        tool = f"import subprocess, sys; subprocess.run([sys.executable, '-c', {engine!r}])"
        runner = ("import os, sys, flow_cpu as f; "
                  f"f.run([sys.executable, '-c', {tool!r}], dict(os.environ))")
        proc = subprocess.Popen([sys.executable, "-B", "-c", runner], cwd=self.tmp / "flow")
        try:
            for _ in range(200):
                if ready.exists():
                    break
                time.sleep(0.05)
            proc.terminate()
            self.assertEqual(proc.wait(timeout=10), 143)
        finally:
            proc.kill()
        time.sleep(2.2)
        self.assertTrue(ready.exists())
        self.assertFalse(late.exists())

    def test_smoke_cleanup_refuses_a_directory_it_does_not_own(self):
        keep = self.tmp / "flow/build/unrelated.txt"
        keep.parent.mkdir(parents=True, exist_ok=True)
        keep.write_text("x")
        request = self.tmp / "flow/request-par-smoke.json"
        doc = json.loads(request.read_text())
        doc["outputs"]["dir"] = "build"
        request.write_text(json.dumps(doc))
        p = subprocess.run([sys.executable, "-B", "-c",
                            "import flow_smoke; flow_smoke.clean_own_outputs()"],
                           cwd=self.tmp / "flow", capture_output=True, text=True)
        self.assertIn("not a directory the smoke flow owns", p.stderr)
        self.assertTrue(keep.exists())

    def test_area_is_attempted_only_without_a_clean_layout(self):
        p = self.run_flow("drc_violations", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        area = self.evidence("area")
        self.assertFalse(area["flow"]["gates"]["establishes_achieved_area"])
        self.assertTrue(any("attempted outline only" in r for r in area["flow"]["reasons"]))

    def test_route_that_does_not_complete_fails_and_downstream_is_blocked(self):
        p = self.run_flow("par_fails", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(self.calls(), ["pdk", "synthesize", "place-and-route"])
        self.assertIn("not reached: step par is BLOCKED", p.stdout)

    def test_routing_drc_violations_are_listed(self):
        p = self.run_flow("par_violations", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        reasons = self.evidence("par")["flow"]["reasons"]
        self.assertTrue(any("29 routing DRC violations" in r for r in reasons), reasons)
        self.assertTrue(any("2 nets with no routed wire" in r for r in reasons))
        self.assertFalse(self.evidence("area")["flow"]["gates"]["establishes_achieved_area"])
        self.assertEqual(self.evidence("drc")["flow"]["verdict"], "PASS")

    def test_a_netlist_that_is_not_the_committed_hold_repair_fails_par(self):
        path = self.tmp / "flow" / "evidence" / "cpu-hold.json"
        doc = json.loads(path.read_text())
        doc["netlist_sha256"] = "f" * 64
        path.write_text(json.dumps(doc))
        p = self.run_flow("clean", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        reasons = self.evidence("par")["flow"]["reasons"]
        self.assertTrue(any("not the one committed cpu-hold.json names" in r for r in reasons))
        self.assertFalse(self.evidence("area")["flow"]["gates"]["establishes_achieved_area"])

    def test_par_report_must_identify_the_actual_input(self):
        p = self.run_flow("wrong_report_input", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        par = self.evidence("par")["flow"]
        self.assertFalse(par["gates"]["netlist_is_committed_hold_repair"])
        self.assertIn("P&R report names a different input", " ".join(par["reasons"]))
        self.assertFalse(self.evidence("area")["flow"]["gates"]["establishes_achieved_area"])

    def test_drc_violations_lvs_mismatch_and_skipped_tie(self):
        for scenario, code, step, verdict in (("drc_violations", 1, "drc", "FAIL"),
                                              ("lvs_mismatch", 1, "lvs", "FAIL"),
                                              ("erc_tie_skipped", 2, "erc", "BLOCKED")):
            with self.subTest(scenario=scenario):
                self.log.unlink(missing_ok=True)
                p = self.run_flow(scenario, "--write")
                self.assertEqual(p.returncode, code, p.stdout + p.stderr)
                rec = self.evidence(step)
                self.assertEqual(rec["flow"]["verdict"], verdict)
                if scenario == "lvs_mismatch":
                    self.assertEqual(self.evidence("control")["flow"]["verdict"], "FAIL")
                    self.assertEqual(self.calls().count("lvs"), 1)
                if scenario == "drc_violations":
                    self.assertIn("2 DRC violations", json.dumps(rec["flow"]["reasons"]))

    def test_supply_control_must_fail_and_must_reach_a_verdict(self):
        p = self.run_flow("control_not_failing", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("control did not fail", json.dumps(self.evidence("control")["flow"]["reasons"]))
        self.log.unlink()
        p = self.run_flow("control_unchecked", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(self.calls().count("lvs"), 2)

    def test_timing_miss_is_recorded_and_a_missing_view_blocks(self):
        p = self.run_flow("timing_miss", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        sta = self.evidence("sta")
        self.assertEqual(sta["flow"]["verdict"], "FAIL")
        self.assertTrue(any("clock-slew setup" in r for r in sta["flow"]["reasons"]))
        self.log.unlink()
        p = self.run_flow("sta_error", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertEqual(self.calls().count("sta"), 3)

    def test_shorts_in_the_route_leave_estimates_and_a_recorded_failure(self):
        p = self.run_flow("extraction_fails", "--write")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        sta = self.evidence("sta")
        self.assertEqual(sta["flow"]["verdict"], "FAIL")
        for rc in sta["rc_conditions"].values():
            self.assertEqual(rc["parasitics"], "estimate_only")
            self.assertIsNone(rc["spef_sha256"])
            self.assertEqual(len(rc["views"]), 4)
            self.assertIn("order_wires", json.dumps(rc["reasons"]))
        self.assertIn("no extracted parasitics", json.dumps(sta["flow"]["reasons"]))

    def test_incomplete_constraints_block_the_view(self):
        p = self.run_flow("timing_incomplete", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        blocked = self.evidence("sta")
        self.assertIn("constraint completeness incomplete", json.dumps(blocked["flow"]["reasons"]))
        self.assertIn("VDD Metal4 straps", json.dumps(self.evidence("control")["flow"]))

    def test_a_failed_route_is_recorded_with_its_trace_and_the_attempted_outline(self):
        p = self.run_flow("par_fails", "--write",
                          "--blocked-issue", "https://example.invalid/1")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        par = self.evidence("par")
        self.assertEqual(par["flow"]["verdict"], "BLOCKED")
        self.assertEqual(par["flow"]["route"]["iterations"], [[0, 373], [1, 29], [2, 40], [3, 29], [4, 29]])
        self.assertEqual(par["flow"]["route"]["plateau_since_iteration"], 3)
        self.assertEqual(par["flow"]["route"]["iterations_observed"], 5)
        self.assertIn("plateaued at 29 violations from optimization iteration 3",
                      json.dumps(par["flow"]["reasons"]))
        self.assertIn("DRT-0206", par["flow"]["stop_cause"])
        self.assertEqual(par["flow"]["attempted_outline"]["core_width_um"], 232.4)
        self.assertEqual(par["flow"]["attempted_outline"]["source"], "adderless_core.cts.def")
        self.assertEqual(par["flow"]["upstream_issue"], "https://example.invalid/1")
        for step in ("drc", "lvs", "erc", "control", "sta"):
            rec = self.evidence(step)
            self.assertEqual(rec["flow"]["verdict"], "BLOCKED", step)
            self.assertIn("not reached: step par is BLOCKED", json.dumps(rec["flow"]["reasons"]))
        area = self.evidence("area")
        self.assertEqual(area["flow"]["verdict"], "FAIL")
        self.assertFalse(area["routed"])
        self.assertTrue(any("no routed layout" in r for r in area["flow"]["reasons"]))
        rec = json.loads(next((self.tmp / "measurements").glob("cpu-core-area-*.json")).read_text())
        self.assertFalse(rec["establishes_achieved_area"])
        self.assertIn("adderless_core.cts.def", rec["reasons"][0])

    def test_replay_rejects_changed_request_netlist_or_artifacts(self):
        p = self.run_flow("clean", "--write")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        original = self.evidence("par")
        fresh = self.run_flow("clean", "--from-par")
        self.assertEqual(fresh.returncode, 0, fresh.stdout + fresh.stderr)
        for scenario, flags in (("clean", ["--utilization", "80"]), ("changed_netlist", [])):
            replay = self.run_flow(scenario, "--from-par", "--write", *flags)
            self.assertEqual(replay.returncode, 2, replay.stdout + replay.stderr)
            self.assertIn("saved route inputs or artifacts differ", replay.stdout)
            self.assertEqual(self.evidence("par"), original)
        gds = self.tmp / "flow/build/par-cpu/adderless_core.gds"
        gds.write_text("a different layout")
        replay = self.run_flow("clean", "--from-par", "--write")
        self.assertEqual(replay.returncode, 2, replay.stdout + replay.stderr)
        self.assertEqual(self.evidence("par"), original)
        self.assertEqual(self.calls().count("place-and-route"), 1)

    def test_failed_fresh_route_supersedes_clean_cache(self):
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)
        failed = self.run_flow("par_fails", "--write", "--utilization", "75")
        self.assertEqual(failed.returncode, 2, failed.stdout + failed.stderr)
        self.assertEqual(self.evidence("area")["requested_utilization_pct"], 75)
        self.log.unlink()
        replay = self.run_flow("clean", "--from-par", "--write", "--utilization", "75")
        self.assertEqual(replay.returncode, 2, replay.stdout + replay.stderr)
        self.assertEqual(self.evidence("par")["flow"]["verdict"], "BLOCKED")
        self.assertEqual(self.calls(), ["pdk", "synthesize"])
        self.assertFalse(self.evidence("area")["flow"]["gates"]["establishes_achieved_area"])

    def test_replay_without_a_manifest_does_not_start_or_grade_a_route(self):
        p = self.run_flow("clean", "--from-par")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("no saved route observation", p.stdout)
        self.assertEqual(self.calls(), ["pdk", "synthesize"])

    def test_control_requires_a_removed_stripe_and_a_vdd_finding(self):
        for case, reason in (("no_stripes", "removed no VDD"),
                             ("control_wrong_net", "did not identify a VDD")):
            with self.subTest(case=case):
                result = self.run_flow(case, "--write")
                self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
                self.assertIn(reason, self.evidence("control")["flow"]["reasons"][0])

        opened = self.run_flow("control_open", "--write")
        self.assertEqual(opened.returncode, 0, opened.stdout + opened.stderr)
        self.assertEqual(self.evidence("control")["flow"]["gates"]["vdd_errors"],
                         ["power.unconnected_pin"])

    def test_signed_off_checks_use_the_applicable_rc_model(self):
        p = self.run_flow("rc_selective", "--write")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        rc = self.evidence("sta")["rc_conditions"]
        for bound, checks in (("min", ["hold"]), ("max", ["setup", "data_oe_release"])):
            result = rc[bound]
            self.assertEqual(result["checks"], checks)
            self.assertEqual(result["rules_sha256"],
                             hashlib.sha256(f"{bound.upper()} model".encode()).hexdigest())
            self.assertEqual(result["spef_content_sha256"], result["rules_sha256"])
            self.assertEqual(len(result["views"]), 4)
            self.assertTrue(all(len(v["clock_slew_pass"]) == 5 for v in result["views"]))

    def test_nominal_and_single_bound_cannot_close_missing_checks(self):
        for bounds in ((), ("min",), ("max",)):
            with self.subTest(bounds=bounds):
                for bound in ("min", "max"):
                    path = self.rules_dir / f"rules.openrcx.gf180mcuC.{bound}"
                    if bound in bounds:
                        path.write_text(f"{bound.upper()} model")
                    else:
                        path.unlink(missing_ok=True)
                p = self.run_flow("clean", "--write")
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                rc = self.evidence("sta")["rc_conditions"]
                self.assertEqual(rc["nominal"]["verdict"], "PASS")
                for bound in ("min", "max"):
                    self.assertEqual(rc[bound]["verdict"], "PASS" if bound in bounds else "BLOCKED")
        (self.rules_dir / "rules.openrcx.gf180mcuC.min").write_text("MAX model")
        identical = self.run_flow("clean", "--write")
        self.assertEqual(identical.returncode, 2, identical.stdout + identical.stderr)
        self.assertIn("RC rules are identical", identical.stdout)

    def test_clock_slew_pass_applies_each_slew_to_the_clock_port(self):
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)
        for slew in (0.1, 1.0):
            scripts = list(self.tmp.glob(f"flow/build/physical/*/sta-*-{slew}/view-*/view.tcl"))
            self.assertEqual(len(scripts), 20)
            for script in scripts:
                lines = script.read_text().splitlines()
                self.assertEqual([l for l in lines if l.startswith("set_input_transition")],
                                 [f"set_input_transition {slew} [all_inputs]"])
                self.assertIn("set_propagated_clock [get_clocks clk]", lines)

    def test_a_clock_that_reaches_no_sink_blocks_timing(self):
        for scenario in ("no_clock_sinks", "no_clock_latency"):
            with self.subTest(scenario=scenario):
                p = self.run_flow(scenario, "--write")
                self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
                sta = self.evidence("sta")["flow"]
                self.assertEqual(sta["verdict"], "BLOCKED")
                self.assertIn("clock propagation not observed", " ".join(sta["reasons"]))

    def test_an_ineligible_route_cannot_pass_timing(self):
        for scenario in ("wrong_report_input", "par_violations"):
            with self.subTest(scenario=scenario):
                p = self.run_flow(scenario, "--write")
                self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
                sta = self.evidence("sta")
                self.assertEqual(sta["flow"]["verdict"], "FAIL")
                self.assertFalse(sta["flow"]["gates"]["eligible_route"])
                self.assertEqual(len(sta["rc_conditions"]["max"]["views"]), 4)

    def test_spef_date_is_not_drift_but_changed_parasitics_are(self):
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)
        again = self.run_flow()
        self.assertEqual(again.returncode, 0, again.stdout + again.stderr)
        (self.rules_dir / "rules.openrcx.gf180mcuC.max").write_text("changed\nMAX model")
        path = self.tmp / "flow" / "evidence" / "cpu-sta-extracted.json"
        doc = json.loads(path.read_text())
        doc["rc_conditions"]["max"]["spef_content_sha256"] = "0" * 64
        path.write_text(json.dumps(doc))
        changed = self.run_flow()
        self.assertEqual(changed.returncode, 1, changed.stdout + changed.stderr)
        self.assertIn("spef_content_sha256", changed.stdout)

    def test_a_view_that_names_another_spef_is_blocked_and_drifts(self):
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)
        path = self.tmp / "flow" / "evidence" / "cpu-sta-extracted.json"
        doc = json.loads(path.read_text())
        other = doc["rc_conditions"]["max"]["views"][0]["klt_sta"]["spef_content_hash"]
        doc["rc_conditions"]["min"]["views"][0]["klt_sta"]["spef_content_hash"] = other
        path.write_text(json.dumps(doc))
        drifted = self.run_flow()
        self.assertEqual(drifted.returncode, 1, drifted.stdout + drifted.stderr)
        self.assertIn("spef_content_hash", drifted.stdout)
        p = self.run_flow("wrong_spef_hash", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("does not identify this condition's SPEF",
                      " ".join(self.evidence("sta")["flow"]["reasons"]))

    def test_a_view_without_an_engine_version_does_not_drift(self):
        spec = importlib.util.spec_from_file_location(
            "flow_physical", REPO / "flow/flow_physical.py")
        physical = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(physical)

        def compared(**reading):
            return physical.comparable("sta", {
                "flow": {"engine_versions": {"openroad": "OpenROAD 26Q3"}},
                "rc_conditions": {"min": {"views": [{"klt_sta": reading}]}}})

        self.assertEqual(compared(), compared(engine_version=None))
        self.assertEqual(compared(), compared(engine_version="26Q3"))
        self.assertNotEqual(compared(), compared(engine_version="24Q1"))

    def test_replay_rejects_changed_physical_inputs(self):
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)
        tlef = (self.tmp / "gf180mcuC/libs.ref/gf180mcu_fd_sc_mcu7t5v0/techlef"
                / "gf180mcu_fd_sc_mcu7t5v0__nom.tlef")
        tlef.write_text(tlef.read_text().replace("BY 3.92", "BY 4.92"))
        p = self.run_flow("clean", "--from-par", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("saved route inputs or artifacts differ", p.stdout)
        self.assertEqual(self.calls().count("place-and-route"), 1)

    def test_failed_pdk_discovery_is_blocked(self):
        p = self.run_flow("pdk_fails")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("PDK discovery failed", p.stdout)
        self.assertIn("no PDK installed", p.stdout)
        self.assertNotIn("Traceback", p.stderr)

    def test_waits_for_the_shared_cpu_build_lock(self):
        with (self.tmp / ".cpu-build.lock").open("a") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            with self.assertRaises(subprocess.TimeoutExpired):
                self.run_flow("clean", "--write", timeout=5)
            self.assertNotIn("synthesize", self.calls())
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)

    def test_blocked_physical_result_and_evidence_drift_are_independent(self):
        self.assertEqual(self.run_flow("par_fails", "--write").returncode, 2)
        reproduced = self.run_flow("par_fails", "--from-par")
        self.assertEqual(reproduced.returncode, 2, reproduced.stdout + reproduced.stderr)
        self.assertIn("committed evidence reproduces", reproduced.stdout)
        par = self.evidence("par")
        par["flow"]["route"]["plateau_violations"] = 999
        (self.tmp / "flow/evidence/cpu-par.json").write_text(json.dumps(par))
        result = self.run_flow("par_fails", "--from-par")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("flow-physical: BLOCKED", result.stdout)
        self.assertIn("evidence drift:", result.stdout)
        self.assertIn("/flow/route/plateau_violations", result.stdout)

    def test_replay_against_a_route_record_without_identity_hashes(self):
        result = self.run_flow("par_fails", "--write")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)

        # The first runner published a date-only measurement and no P&R hashes.
        area = self.evidence("area")
        del area["flow"]["measurement"]
        evidence = self.tmp / "flow/evidence"
        (evidence / "cpu-area.json").write_text(json.dumps(area))
        measurement = measurement_doc(area)
        legacy = self.tmp / "measurements" / f"cpu-core-area-{measurement['recorded_at']}.json"
        legacy.write_text(json.dumps(measurement))
        par = self.evidence("par")
        del par["flow"]["physical_inputs"], par["flow"]["route_artifacts"]
        par_path = evidence / "cpu-par.json"
        par_path.write_text(json.dumps(par))

        result = self.run_flow("par_fails", "--from-par")
        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("committed evidence reproduces", result.stdout)
        self.assertEqual(self.calls().count("place-and-route"), 1)
        self.assertEqual(self.evidence("par"), par)

        par["flow"]["route"]["plateau_violations"] += 1
        par_path.write_text(json.dumps(par))
        result = self.run_flow("par_fails", "--from-par")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("/flow/route/plateau_violations", result.stdout)

        par["flow"]["route"]["plateau_violations"] -= 1
        par["flow"]["route_artifacts"] = {"adderless_core.cts.def": "f" * 64}
        par_path.write_text(json.dumps(par))
        result = self.run_flow("par_fails", "--from-par")
        self.assertEqual(result.returncode, 1, result.stdout + result.stderr)
        self.assertIn("/flow/route_artifacts/adderless_core.cts.def", result.stdout)

    def test_same_day_measurements_keep_their_step_records(self):
        self.assertEqual(self.run_flow("par_fails", "--write").returncode, 2)
        old = self.tmp / self.evidence("area")["flow"]["measurement"]
        saved = old.read_bytes()
        p = self.run_flow("clean", "--write")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        new = self.tmp / self.evidence("area")["flow"]["measurement"]
        self.assertNotEqual(old, new)
        self.assertEqual(saved, old.read_bytes())
        for path, verdict in ((old, "BLOCKED"), (new, "PASS")):
            measurement = json.loads(path.read_bytes())
            self.assertEqual(measurement["evidence"]["par"]["flow"]["verdict"], verdict)
            self.assertEqual(set(measurement["evidence"]),
                             {"par", "area", "drc", "lvs", "erc", "control", "sta"})
        doc = json.loads(new.read_text())
        doc["core_width_um"] += 1
        new.write_text(json.dumps(doc))
        drift = self.run_flow("clean", "--from-par")
        self.assertEqual(drift.returncode, 1, drift.stdout + drift.stderr)
        self.assertIn("/core_width_um", drift.stdout)
        new.unlink()
        drift = self.run_flow("clean", "--from-par")
        self.assertEqual(drift.returncode, 1, drift.stdout + drift.stderr)
        self.assertIn("missing measurement", drift.stdout)

    def test_legacy_measurement_keeps_support_when_latest_is_replaced(self):
        measurements = self.tmp / "measurements"
        measurements.mkdir(exist_ok=True)
        old = measurements / "cpu-core-area-2026-12-28.json"
        shutil.copy(REPO / "measurements" / old.name, old)
        saved = old.read_bytes()
        # The tree as it was when only the date-named record existed: the
        # step records the runner bundled alongside it on replacing them.
        bundle, = (REPO / "measurements").glob("cpu-core-area-2026-12-28-*.json")
        for name, rec in json.loads(bundle.read_text())["evidence"].items():
            file = {"control": "cpu-supply-control", "sta": "cpu-sta-extracted"}.get(name, f"cpu-{name}")
            path = self.tmp / "flow" / "evidence" / f"{file}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(rec))
        par = self.evidence("par")
        p = self.run_flow("clean", "--write")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(saved, old.read_bytes())
        previous, = [json.loads(path.read_text()) for path in measurements.glob("cpu-core-area-*.json")
                     if path != old and path != self.tmp / self.evidence("area")["flow"]["measurement"]]
        self.assertEqual(previous["evidence"]["par"], par)
        self.assertEqual(previous["core_area_mm2"], json.loads(saved)["core_area_mm2"])

    def test_timeout_stops_engine_with_redirected_output(self):
        ready = self.tmp / "started"
        artifact = self.tmp / "late.def"
        worker = ("import sys,time; from pathlib import Path; "
                  "Path(sys.argv[1]).touch(); time.sleep(1.3); Path(sys.argv[2]).touch()")
        parent = ("import subprocess,sys,time; "
                  "subprocess.Popen(sys.argv[1:], stdout=subprocess.DEVNULL, "
                  "stderr=subprocess.DEVNULL); time.sleep(10)")
        result = run_klt([sys.executable, "-c", parent, sys.executable, "-c", worker,
                          str(ready), str(artifact)], dict(os.environ), 1)
        self.assertTrue(ready.is_file())
        self.assertIsNone(result[0])
        self.assertIn("within 1s", result[2])
        time.sleep(0.5)
        self.assertFalse(artifact.exists())

    def test_bus_release_is_held_to_its_budget(self):
        for scenario, rc, word in (("release_budget", 2, "release budget is 74.500000"),
                                   ("release_late", 1, "released 12.0 ns")):
            p = self.run_flow(scenario, "--write")
            self.assertEqual(p.returncode, rc, p.stdout + p.stderr)
            reasons = self.evidence("sta")["flow"]["reasons"]
            self.assertTrue(any(word in r for r in reasons), reasons)

    def test_only_the_first_synchronizer_stage_may_be_unconstrained(self):
        p = self.run_flow("irq_open", "--write")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(self.evidence("sta")["design_endpoints"]["irq_first_stage"], "_s1_/D")
        for scenario in ("irq_open_other", "irq_open_extra"):
            p = self.run_flow(scenario, "--write")
            self.assertEqual(p.returncode, 2, scenario + p.stdout + p.stderr)

    def test_required_interface_paths_are_recorded_or_block(self):
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)
        for cond, mode in (("max", "max"), ("min", "min")):
            view = self.evidence("sta")["rc_conditions"][cond]["views"][0]
            for corner in view["clock_slew_pass"].values():
                for name in ("ack_output", "vector_capture", "irq_second_stage"):
                    self.assertEqual(corner[f"{name}_{mode}"]["status"], "ok")
        p = self.run_flow("no_ack_path", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        reasons = self.evidence("sta")["flow"]["reasons"]
        self.assertTrue(any("no clock-slew ack_output" in r for r in reasons), reasons)

    def test_layer_map_is_part_of_replay_and_published_identity(self):
        self.assertEqual(self.run_flow("clean", "--write").returncode, 0)
        flow = self.evidence("par")["flow"]
        name = "libs.tech/klayout/tech/gf180mcu.map"
        self.assertIn(name, flow["physical_inputs"])
        self.assertIn("adderless_core.def", flow["route_artifacts"])
        (self.tmp / "gf180mcuC" / name).write_text("Metal4 NET 47 0\n")
        p = self.run_flow("clean", "--from-par", "--write")
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("differ from this run", p.stdout)
        p = self.run_flow("clean")
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertIn("/flow/physical_inputs", p.stdout)

    def test_smoke_cleanup_keeps_cpu_state(self):
        keep = self.tmp / "flow/build/par-cpu/observation.json"
        drop = self.tmp / "flow/build/par/old.def"
        for path in (keep, drop):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("x")
        subprocess.run([sys.executable, "-B", "-c",
                        "import flow_smoke; flow_smoke.clean_own_outputs()"],
                       cwd=self.tmp / "flow", check=True)
        self.assertTrue(keep.exists())
        self.assertFalse(drop.exists())

    def test_termination_stops_the_engine_before_the_runner_exits(self):
        ready, late = self.tmp / "started", self.tmp / "late.def"
        worker = ("import time; from pathlib import Path; "
                  f"Path({str(ready)!r}).touch(); time.sleep(2); Path({str(late)!r}).touch()")
        runner = ("import os, signal, sys, flow_physical as f; "
                  "signal.signal(signal.SIGTERM, f.terminate); "
                  f"f.run_klt([sys.executable, '-c', {worker!r}], dict(os.environ), 30)")
        proc = subprocess.Popen([sys.executable, "-B", "-c", runner], cwd=self.tmp / "flow")
        try:
            for _ in range(200):
                if ready.exists():
                    break
                time.sleep(0.05)
            proc.terminate()
            self.assertEqual(proc.wait(timeout=10), 143)
        finally:
            proc.kill()
        time.sleep(2.2)
        self.assertTrue(ready.exists())
        self.assertFalse(late.exists())

    def test_a_clean_run_needs_no_upstream_issue(self):
        p = self.run_flow("clean", "--write")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertNotIn("upstream_issue", self.evidence("par")["flow"])

    def test_make_targets_use_pinned_python_for_gds_edit(self):
        python = venv_dir(self.tmp) / "bin/python"
        python.write_text(f"#!{sys.executable}\nimport sys\nprint(' '.join(sys.argv[1:]))\n")
        python.chmod(0o755)
        result = subprocess.run(["make", "-s", "--no-print-directory", "-f", str(REPO / "Makefile"),
                                 "FV_VENV=venv", "flow-cpu-par", "flow-cpu-par-write"],
                                cwd=self.tmp, capture_output=True, text=True)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertEqual([line.rstrip() for line in result.stdout.splitlines()],
                         [f"flow/{script}.py --venv venv{flag}"
                          for flag in ("", " --write")
                          for script in ("flow_physical", "routed_checks")])

    def test_missing_pin_command_blocks_before_any_step(self):
        p = self.run_flow("clean", engines=False)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("BLOCKED: host engine(s) not on PATH: openroad, yosys", p.stdout)


def venv_dir(tmp):
    return tmp / "venv"


class KltResultTests(unittest.TestCase):
    """flow_smoke.klt_result is the one reading of a finished klt
    invocation, and both runners return it for the streams and exit code
    their own subprocess produced."""

    ERROR = json.dumps({"schema_version": 1, "error": {
        "command": "drc", "message": "deck not found"}})
    NO_REPORT = "klt exit {} with no JSON report: {}"
    # (stdout, stderr, exit code) -> (report, why-not)
    CASES = (
        ('{"status": "ok"}', "", 0, ({"status": "ok"}, "")),
        ('{"status": "violations"}', "engine log", 3, ({"status": "violations"}, "")),
        ("engine log", '{"status": "ok"}', 0, ({"status": "ok"}, "")),
        # stdout parsed, so stderr is not consulted.
        ('{"status": "ok"}', ERROR, 0, ({"status": "ok"}, "")),
        ("[1, 2]", '{"status": "ok"}', 0, (None, NO_REPORT.format(0, '[1, 2]{"status": "ok"}'))),
        ("null", '{"status": "ok"}', 4, (None, NO_REPORT.format(4, 'null{"status": "ok"}'))),
        ('"ok"', "", 0, (None, NO_REPORT.format(0, '"ok"'))),
        ("engine log", "[]", 1, (None, NO_REPORT.format(1, "engine log[]"))),
        ("", "", 0, (None, NO_REPORT.format(0, ""))),
        ("\n out \n", " Traceback \n", 1, (None, NO_REPORT.format(1, "out \n Traceback"))),
        ("o" * 700, "e" * 700, 2, (None, NO_REPORT.format(2, "e" * 600))),
        ("o" * 700, "e" * 200 + "\n", 2, (None, NO_REPORT.format(2, "o" * 400 + "e" * 200))),
        (ERROR, "", 2, (None, "klt error: deck not found")),
        ("engine log", ERROR, 1, (None, "klt error: deck not found")),
        ('{"error": "no deck"}', "", 2, (None, "klt error: no deck")),
        ('{"error": {"command": "drc"}}', "", 2, (None, "klt error: None")),
        ('{"error": null, "status": "ok"}', "", 0, (None, "klt error: None")),
        (json.dumps({"error": {"message": "a" * 100 + "b" * 600 + " \n"}}), "", 2,
         (None, "klt error: " + "b" * 600)),
    )
    EMIT = ("import sys; sys.stdout.write(sys.argv[1]); "
            "sys.stderr.write(sys.argv[2]); sys.exit(int(sys.argv[3]))")

    def runners(self):
        env = dict(os.environ)
        return (("smoke", lambda cmd: flow_smoke.run_klt(cmd, env)),
                ("physical", lambda cmd: run_klt(cmd, env, 60)))

    def test_completed_invocation_is_read_one_way(self):
        for out, err, code, (report, why) in self.CASES:
            proc = subprocess.CompletedProcess(["klt"], code, out, err)
            self.assertEqual(flow_smoke.klt_result(proc), (report, code, why), (out, err))

    def test_both_runners_return_the_shared_reading_of_their_own_run(self):
        for out, err, code, (report, why) in self.CASES:
            cmd = [sys.executable, "-c", self.EMIT, out, err, str(code)]
            for name, run in self.runners():
                self.assertEqual(run(cmd), (report, code, why), (name, out, err))

    def test_both_runners_delegate_to_the_shared_parser(self):
        seen = []

        def reading(proc):
            seen.append((proc.stdout, proc.stderr, proc.returncode))
            return "report", "code", "why"

        cmd = [sys.executable, "-c", self.EMIT, "out", "err", "5"]
        with patch.object(flow_smoke, "klt_result", reading):
            for name, run in self.runners():
                self.assertEqual(run(cmd), ("report", "code", "why"), name)
        self.assertEqual(seen, [("out", "err", 5)] * 2)

    def test_a_run_that_did_not_finish_is_not_parsed(self):
        def reading(proc):
            self.fail("parsed a klt run that did not complete")

        sleeper = [sys.executable, "-c", "import time; time.sleep(30)"]
        env = dict(os.environ)
        with tempfile.TemporaryDirectory(prefix="flow-klt-") as empty, \
                patch.object(flow_smoke, "klt_result", reading), \
                patch.object(flow_smoke, "KLT_TIMEOUT_S", 1):
            missing = [str(Path(empty) / "klt")]
            for name, run in self.runners():
                report, code, why = run(missing)
                self.assertEqual((report, code), (None, None), name)
                self.assertTrue(why.startswith("cannot run klt: "), (name, why))
            self.assertEqual(flow_smoke.run_klt(sleeper, env),
                             (None, None, "klt did not complete within 1s"))
            self.assertEqual(run_klt(sleeper, env, 1),
                             (None, None, "klt did not complete within 1s"))


class RoutedEvidenceTests(unittest.TestCase):
    def setUp(self):
        with patch.object(sys, "path", [str(REPO / "flow"), *sys.path]):
            import routed_checks
        self.routed = routed_checks
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.evidence = root / "evidence.json"
        self.lock = root / routed_checks.cpu.LOCK_REL
        self.enterContext(patch.multiple(routed_checks, REPO=root, EVIDENCE=self.evidence))
        self.enterContext(patch.object(routed_checks.cpu, "REPO", root))
        self.record = {"verdict": "PASS", "reasons": []}
        self.enterContext(patch.object(routed_checks, "observe", side_effect=self.observe))

    def require_lock(self):
        with self.lock.open("a") as contender, self.assertRaises(BlockingIOError):
            fcntl.flock(contender, fcntl.LOCK_EX | fcntl.LOCK_NB)

    def observe(self, klt, env):
        self.require_lock()
        return self.record

    def run_checks(self, *flags):
        with patch.object(sys, "argv", ["routed_checks.py", *flags]):
            return self.routed.main()

    def test_lock_spans_atomic_replace_and_evidence_comparison(self):
        replace = os.replace

        def publish(src, dst):
            self.require_lock()
            self.assertEqual(Path(dst), self.evidence)
            self.assertEqual(json.loads(Path(src).read_text()), self.record)
            replace(src, dst)

        with patch.object(os, "replace", side_effect=publish) as writer:
            self.assertEqual(self.run_checks("--write"), 0)
            writer.assert_called_once()

        diff_paths = self.routed.cpu.diff_paths

        def compare(*args):
            self.require_lock()
            return diff_paths(*args)

        with patch.object(self.routed.cpu, "diff_paths", side_effect=compare):
            self.assertEqual(self.run_checks(), 0)
            self.record["netlist_sha256"] = "another route"
            self.assertEqual(self.run_checks(), 1)

    def test_failed_publication_preserves_previous_evidence(self):
        self.evidence.write_text("previous record")
        with patch.object(os, "replace", side_effect=OSError("write failed")):
            self.assertEqual(self.run_checks("--write"), 2)
        self.assertEqual(self.evidence.read_text(), "previous record")


class CornerEvidenceTests(unittest.TestCase):
    """Check mode of flow/corner_evidence.py (issue #151).  The committed
    item-5 and item-8 reports stand in for the tool runs, so main() only
    compares.  A reinstall of the same PDK files changes the time the
    reports give for the install, and nothing else."""

    CHARACTERIZATION = "sta-characterization.json"
    MODES = (((), 10), (("--characterization",), 1))  # flags, files compared
    STA_DRIFT = ((("provenance", "pdk", "install", "sha256"), "another install"),
                 (("provenance", "pdk", "install", "version"), "another revision"),
                 (("provenance", "pdk", "version"), "open_pdks another revision"),
                 (("corners", 0, "worst_slack_ns"), -999.0))

    def setUp(self):
        with patch.object(sys, "path", [str(REPO / "flow"), *sys.path]):
            import corner_evidence
        self.corner = corner_evidence
        self.committed = corner_evidence.OUT
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        # main() takes the build lock under the flow's REPO.
        self.enterContext(patch.object(corner_evidence.cpu, "REPO", self.root))
        self.enterContext(patch.multiple(
            corner_evidence, sta_reports=self.sta_reports,
            agreement_reports=self.agreement_reports))

    def fresh(self, *names):
        """What the tools would report: the committed reports, edited."""
        reports = {name: json.loads((self.committed / name).read_text()) for name in names}
        for name, report in reports.items():
            if self.edit:
                self.edit(name, report)
        self.reported.update(reports)
        self.native.update(copy.deepcopy(reports))
        return reports

    def sta_reports(self, klt, env, route, *, characterization=False):
        if characterization:
            return self.fresh(self.CHARACTERIZATION)
        return self.fresh(*(self.corner.sta_name(*view) for view in self.corner.VIEWS))

    def agreement_reports(self, klt, env, route):
        return self.fresh(self.corner.AGREEMENT, self.corner.REQUEST)

    def run_main(self, *flags, edit=None):
        """-> (exit, output).  `reported` are the reports main() was handed
        and `native` is what they said before it saw them."""
        self.edit, self.reported, self.native = edit, {}, {}
        out = io.StringIO()
        with patch.object(sys, "argv", ["corner_evidence.py", *flags]), \
                contextlib.redirect_stdout(out):
            status = self.corner.main()
        return status, out.getvalue().strip()

    @staticmethod
    def install_times(reports):
        return {report["provenance"]["pdk"]["install"].get("synced")
                for report in reports.values() if (report.get("provenance") or {}).get("pdk")}

    def reinstalled(self, synced="2027-01-01T00:00:00Z", change=None):
        """Every report that names a PDK install gives it this time, or none.
        `change` is one (report, path, value) that differs as well."""
        def edit(name, report):
            if (report.get("provenance") or {}).get("pdk"):
                install = report["provenance"]["pdk"]["install"]
                install.pop("synced")
                if synced is not None:
                    install["synced"] = synced
            if change and change[0] == name:
                *parents, last = change[1]
                for key in parents:
                    report = report[key]
                report[last] = change[2]
        return edit

    def test_the_pdk_install_time_is_not_drift(self):
        edits = {"as committed": None, "another time": self.reinstalled(),
                 "no time": self.reinstalled(None)}
        for flags, files in self.MODES:
            for install, edit in edits.items():
                with self.subTest(flags=flags, install=install):
                    self.assertEqual(self.run_main(*flags, edit=edit),
                                     (0, f"corner-evidence: PASS ({files} files reproduce)"))

    def test_pdk_identity_timing_and_the_agreement_run_are_still_drift(self):
        corner = self.corner
        # The last timing report: eight install times ahead of it would use
        # up the drift message.
        cases = [(flags, (name, path, value))
                 for flags, name in (((), corner.sta_name(*corner.VIEWS[-1])),
                                     (("--characterization",), self.CHARACTERIZATION))
                 for path, value in self.STA_DRIFT]
        cases += [((), (corner.AGREEMENT, ("passed_count",), 0)),
                  ((), (corner.REQUEST, ("hdl_toplevel",), "another_core"))]
        for flags, change in cases:
            where = change[0] + "".join(f"/{key}" for key in change[1])
            with self.subTest(drift=where):
                self.assertEqual(self.run_main(*flags, edit=self.reinstalled(change=change)),
                                 (1, f"corner-evidence: FAIL: drift at {where}"))

    def test_only_the_install_time_leaves_the_comparison(self):
        for report in ({}, {"provenance": {}}, {"provenance": {"pdk": None}},
                       {"provenance": {"pdk": {"version": "a"}}},
                       {"provenance": {"pdk": {"install": None}}}):
            self.assertEqual(self.corner.comparable(report), report)
        install = {"sha256": "a", "version": "b", "via": "c"}
        pdk = {"name": "d", "source": "e", "version": "f", "install": install}
        report = {"provenance": {"pdk": {**pdk, "install": {**install, "synced": "g"}}}}
        self.assertEqual(self.corner.comparable(report), {"provenance": {"pdk": pdk}})

    def test_comparison_keeps_the_reports_and_write_publishes_the_install_time(self):
        for flags, files in self.MODES:
            out = self.root / f"corner-{files}"

            def published():
                return {path.name: json.loads(path.read_text()) for path in out.iterdir()}
            with self.subTest(flags=flags), patch.object(self.corner, "OUT", out):
                self.assertEqual(
                    self.run_main("--write", *flags, edit=self.reinstalled("now")),
                    (0, f"corner-evidence: PASS ({files} files written)"))
                written = published()
                self.assertEqual(written, self.native)
                self.assertEqual(self.install_times(written), {"now"})
                # A later reinstall reproduces that evidence, and the
                # comparison changes neither side.
                self.assertEqual(self.run_main(*flags, edit=self.reinstalled("later"))[0], 0)
                self.assertEqual(self.reported, self.native)
                self.assertEqual(self.install_times(self.reported), {"later"})
                self.assertEqual(published(), written)


class RoutedRecords(unittest.TestCase):
    """The routed design records against the DR-0001 and DR-0006 requirements."""

    def test_routed_noadder_record_keeps_cones_and_operand_classifications(self):
        evidence = REPO / "flow/evidence"
        par = json.loads((evidence / "cpu-par.json").read_text())["flow"]
        routed = json.loads((evidence / "cpu-routed.json").read_text())
        mapped = json.loads((evidence / "cpu-noadder.json").read_text())
        inventory = routed["noadder"]
        self.assertEqual(inventory["inputs"]["netlist"]["sha256"],
                         par["route_artifacts"]["adderless_core.v"])
        outputs = {c["output"] for c in mapped["cones"] if c["output"].startswith("output ")}
        for view in (inventory, inventory["transparent_latches"]):
            cones = view["cones"]
            self.assertEqual({c["output"] for c in cones if c["output"].startswith("output ")},
                             outputs)
            self.assertTrue(all(c["class"] for c in cones))
            self.assertTrue(any(c.get("register") for c in cones))
            for witness in view["carry_signatures"]:
                self.assertTrue(witness["sources"])
                if witness["verdict"] == "excluded":
                    self.assertTrue(witness["reason"])
        self.assertEqual(sum(w["verdict"] == "excluded" for w in inventory["carry_signatures"]),
                         inventory["excluded_signatures"])

    def test_repair_targets_follow_the_dr0006_budgets(self):
        with patch.object(sys, "path", [str(REPO / "flow"), *sys.path]):
            from flow_cpu import sdc
        budgets = sdc(0.05, 1.0)
        got = json.loads((REPO / "flow/request-par.json").read_text())["constraints"]
        inputs = dict(budgets["input_delays"])
        del inputs["irq"]  # the excepted asynchronous input: not repaired
        self.assertEqual(got["input_delays"], inputs)
        outputs = budgets["output_delays"]
        self.assertEqual(set(got["output_delays"]), set(outputs))
        for port, bound in got["output_delays"].items():
            if port.startswith("select["):
                # tighter than the budget, for the load P&R cannot set
                self.assertGreater(bound["max_ns"], outputs[port]["max_ns"])
                self.assertEqual(bound["min_ns"], outputs[port]["min_ns"])
            elif port != "data_oe":  # data_oe aims at its release deadline
                self.assertEqual(bound, outputs[port], port)
        self.assertGreater(got["hold_margin_ns"], budgets["clock_uncertainty_ns"])


if __name__ == "__main__":
    unittest.main()

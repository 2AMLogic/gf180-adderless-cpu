"""With-adder comparison flow (DR-0006 row 11, issue #87).

Measures what leaving the adder out buys: the product core
(`adderless`) and the DR-0006 baseline (`adder-ref`, the same core with
`ADD A,r` on the seven SHL-slot aliases; variants/adder_ref/) through the
same steps, in one run, with the same library, tool versions, mapping
boundary (`adderless_core`), clock and interface constraints and mapping
settings. The runner checks both requests and the effective Liberty
decks. It rewrites source paths and output directories under its own
build tree. The only mapping difference is the product's `addf`/`addh`
exclusion, which DR-0006 lifts for the baseline.

Steps, per variant unless said:
  synth      klt synthesize from the committed request
             (flow/request-synth-cpu.json, flow/request-synth-adder-ref.json)
  hold       OpenROAD hold repair at the five DR-0006 views, as flow_cpu.py
             runs it: the same sdc(), the same data_oe buffers
  noadder    tools/check_no_adder.py on the repaired netlist and the
             elaborated core.  The product must pass; the baseline must be
             rejected, for adder cells or two-word carries
  sim-rtl    the variant's cocotb suites on its RTL: the product's
             test_cpu + test_agreement, the baseline's
             test_adder_ref_cpu + test_adder_ref_agreement.  Then the
             control: the product RTL through the baseline's suite must
             fail exactly the ADD tests
  sim        the same suites on the hold-repaired mapped netlist, through
             the state map; the baseline's traces of the 23 shared
             programs must reproduce the product's committed ones
  sta-max,   klt sta netlist estimates at the five views and both
  sta-min    electrical endpoints, plus OpenROAD's clock-slew reading and
             the falling data_oe check, as flow_cpu.py runs them
  workloads  variants/adder_ref/workloads.py: cycles and program bytes of
             the addition workloads on both cores
  then `summary`: the deltas (adderless minus adder-ref), from which the
  table is generated

Everything is recorded in measurements/adder-ref-comparison.json and the
generated measurements/adder-ref-comparison.md.  Check mode (default)
re-runs and requires both to reproduce. --write publishes a complete
pair after admission and table rendering. A measured timing miss remains
evidence. Blocked runs keep diagnostics under flow/build/compare/. All
numbers are pre-layout estimates: summed cell area from the typical
Liberty view, netlist-estimate timing with zero wire delay and an ideal
clock, engine-default power activity.  An STA fmax is not a demonstrated
clock meeting setup and hold, and DR-0006 measures row 10 on the routed
outline.

Statuses and exit codes: PASS 0, FAIL 1 (an unmet gate, or a recorded
timing miss -- for either core, never tuned away for one), BLOCKED 2 (a
tool, report, netlist or trace missing).  Same convention as
flow/flow_cpu.py, whose functions this runner reuses.
"""

from __future__ import annotations

import argparse
import ast
import copy
import fcntl
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "verification"))
sys.path.insert(0, str(REPO / "flow"))
sys.path.insert(0, str(REPO / "variants" / "adder_ref"))

import flow_cpu as fc  # noqa: E402
import check_no_adder as noadder  # noqa: E402
import agreement_ref  # noqa: E402
from agreement import suite, traces  # noqa: E402

EXIT, RANK = fc.EXIT, fc.RANK
VARIANT = REPO / "variants" / "adder_ref"
RECORD = REPO / "measurements" / "adder-ref-comparison.json"
TABLE = REPO / "measurements" / "adder-ref-comparison.md"
BUILD = fc.BUILD_REL / "compare"
WORK = BUILD / "work"
NOMINAL = "tt_025C_5v00"

VARIANTS = {
    "adderless": {
        "core": "rtl/adderless_core.v",
        "request": "flow/request-synth-cpu.json",
        "rtl_tests": [("test_cpu", "verification"),
                      ("test_agreement", "verification")],
    },
    "adder-ref": {
        "core": "variants/adder_ref/adder_ref_core.v",
        "request": "flow/request-synth-adder-ref.json",
        "rtl_tests": [("test_adder_ref_cpu", "variants/adder_ref"),
                      ("test_adder_ref_agreement", "variants/adder_ref")],
    },
}
ORDER = list(VARIANTS)
ADD_TESTS = ("add_all_seven_encodings_exhaustive", "dr0006_add_admission_cases",
             "add_carries_propagate", "add_flags_survive_interrupt",
             "add_is_not_shl_and_shl_stays",
             "add_of_unwritten_register_is_refused")
# The two product tests the baseline suite re-registers with ADD where
# DR-0006 puts it; they fail on the product core too.
ADD_EXPECTING = ADD_TESTS + ("every_defined_opcode", "boundary_values")


# --------------------------------------------------------------- helpers
def liberty_areas(libs: Path) -> dict:
    """Cell area of the typical Liberty view, from the file itself."""
    text = (libs / "lib" / f"{fc.LIB}__{NOMINAL}.lib").read_text()
    return {m[1]: float(m[2]) for m in re.finditer(
        r"^\s*cell\s*\((\S+)\)\s*\{\s*\n\s*area\s*:\s*([0-9.]+)", text, re.M)}


def area_of(counts: dict, areas: dict) -> float:
    missing = sorted(set(counts) - set(areas))
    if missing:
        raise ValueError(f"no Liberty area for {missing[:4]}")
    return round(sum(areas[c] * n for c, n in counts.items()), 4)


def pdk_library(klt: Path, env: dict) -> Path:
    """Use the asset path resolved by KLT for either PDK_ROOT layout."""
    cmd = [str(klt), "pdk", "find", "--pdk", fc.PDK_VARIANT, "--format", "json"]
    found, code, why = fc.run(cmd, env)
    if found is None or code != 0:
        raise ValueError(why or f"PDK lookup exited with status {code}")
    assets = found.get("assets")
    libs_ref = assets.get("libs_ref") if isinstance(assets, dict) else None
    if not isinstance(libs_ref, str) or not libs_ref:
        raise ValueError("KLT did not resolve the libs_ref asset")
    library = Path(libs_ref) / fc.LIB
    required = [
        *(library / "lib" / f"{fc.LIB}__{corner}.lib" for corner in fc.CORNERS),
        library / "lef" / f"{fc.LIB}.lef",
        library / "techlef" / f"{fc.LIB}__nom.tlef",
        library / "verilog" / "primitives.v",
        library / "verilog" / f"{fc.LIB}.v",
    ]
    for path in required:
        if not path.is_file():
            raise FileNotFoundError(f"missing PDK asset: {path}")
    return library


def exclusions(name):
    return [] if name == "adder-ref" else [f"{fc.LIB}__addf_*", f"{fc.LIB}__addh_*"]


def synthesis_requests():
    """Check every mapping option before running either build. Only the core,
    adder exclusion and scratch directory may differ."""
    requests = {}
    shared = {}
    for name, variant in VARIANTS.items():
        path = REPO / variant["request"]
        requests[name] = json.loads(path.read_text())
        doc = copy.deepcopy(requests[name])
        sources = [(path.parent / src).resolve() for src in doc.pop("sources")]
        if sources != [REPO / variant["core"], REPO / "rtl/adderless_cpu.v"]:
            raise ValueError(f"{name}: unexpected synthesis sources")
        if set(doc.pop("outputs")) != {"dir"}:
            raise ValueError(f"{name}: unexpected synthesis outputs")
        if doc["constraints"].pop("dont_use") != exclusions(name):
            raise ValueError(f"{name}: unexpected cell exclusions")
        if doc["pdk"] != {"cell_library": fc.LIB, "corner": NOMINAL}:
            raise ValueError(f"{name}: expected {fc.LIB} at {NOMINAL}")
        if doc["hdl_toplevel"] != "adderless_core" or doc["engine"] != "yosys":
            raise ValueError(f"{name}: unexpected synthesis boundary or engine")
        shared[name] = doc
    if shared["adderless"] != shared["adder-ref"]:
        raise ValueError("synthesis settings differ between variants")
    return requests


def synth_variant(klt: Path, env: dict, name: str, doc: dict) -> dict:
    """Rebase sources and isolate outputs from the product's flow-cpu run."""
    original = REPO / VARIANTS[name]["request"]
    work = REPO / WORK / name / "synth"
    request = work.parent / "synth-request.json"
    doc = dict(doc, sources=[os.path.relpath(original.parent / src, request.parent)
                             for src in doc["sources"]], outputs={"dir": work.name})
    fc.dump(request, doc)
    cmd = [str(klt), "synthesize", str(request), "--pdk", fc.PDK_VARIANT,
           "--format", "json"]
    report, _, why = fc.run(cmd, env)
    log = work / "synth_adderless_core.run.log"
    netlist = work / "adderless_core_synth.v"
    if report is None or not log.exists() or not netlist.exists():
        return {"report": None, "why": why or "synthesis artifacts missing"}
    return {"report": report, "netlist": netlist, "log": log,
            "sha": fc.sha256(netlist),
            "request_sha": fc.sha256(original)}


def synth_record(name: str, s: dict, areas: dict, deck_hash: str) -> tuple:
    """-> (summary, reasons) of one synthesis; the summary is what the
    record keeps."""
    resp = s["report"]
    reasons = []
    if resp.get("status") != "ok" or \
            (resp.get("structural") or {}).get("has_critical") is not False:
        reasons.append(f"status {resp.get('status')!r}")
    if resp.get("netlist_sha256") != s["sha"]:
        reasons.append("netlist sha256 differs from the response")
    excl = resp.get("cell_exclusions") or {}
    want = exclusions(name)
    for kind in ("effective", "requested"):
        if excl.get(kind) != want:
            reasons.append(f"{kind} cell exclusions {excl.get(kind)}, expected {want}")
    provenance = resp.get("provenance") or {}
    deck = provenance.get("deck") or {}
    # The install identity is independent of KLT's lookup route.
    resolved_pdk = provenance.get("pdk") or {}
    pdk = {key: resolved_pdk.get(key) for key in ("name", "version")}
    if deck.get("name") != f"{fc.LIB}__{NOMINAL}" or deck.get("content_hash") != deck_hash:
        reasons.append(f"unexpected synthesis deck: {deck}")
    if pdk.get("name") != fc.PDK_VARIANT or not pdk.get("version"):
        reasons.append(f"unexpected synthesis PDK: {pdk}")
    cells = resp.get("instance_counts_by_type") or {}
    adders = {c: n for c, n in cells.items() if noadder.ADDER_CELL_RE.search(c)}
    if name == "adderless" and adders:
        reasons.append(f"adder cells in the product netlist: {adders}")
    summary = {
        "request": VARIANTS[name]["request"],
        "request_sha256": s["request_sha"],
        "core_sha256": fc.sha256(REPO / VARIANTS[name]["core"]),
        "wrapper_sha256": fc.sha256(REPO / "rtl/adderless_cpu.v"),
        "netlist_sha256": resp.get("netlist_sha256"),
        "cell_library": fc.LIB, "corner": NOMINAL, "pdk": pdk,
        "deck": deck,
        "instance_count": resp.get("instance_count"),
        "area_um2": resp.get("area_um2"),
        "sequential_area_um2": resp.get("sequential_area_um2"),
        "cell_area_summed_um2": area_of(cells, areas),
        "cells": cells, "adder_cells": adders,
        "cell_exclusions": excl, "abc_timing": resp.get("timing")}
    return summary, reasons


def hold_record(hr: dict, areas: dict) -> dict:
    counts = fc.cell_counts(noadder, hr["netlist"].read_text()) if hr["netlist"] else {}
    return {
        "synth_netlist_sha256": hr["synth_sha"], "netlist_sha256": hr["sha"],
        "cells_added": hr["cells_added"], "data_oe_buffers": fc.OE_BUFFERS,
        "data_oe_release_deadline_ns": fc.OUT_RELEASE_NS,
        "views": hr["views"], "constraints": fc.sdc(fc.HOLD_LOAD_PF, fc.HOLD_SLEW_NS),
        "placement": "none", "wire_parasitics": "none",
        "engine": "openroad repair_timing -hold -hold_margin 0.0",
        "reasons": hr["reasons"],
        "instance_count": sum(counts.values()) if counts else None,
        "cell_area_summed_um2": area_of(counts, areas) if counts else None,
        "cells": counts}


def noadder_record(result: dict, name: str) -> tuple:
    """-> (summary, verdict, reasons). The product must pass (exit 0).
    The baseline requires a mapped adder instance or a fully located
    A + register carry signature. Keep uncertain signatures and elaboration
    findings as supporting diagnostics."""
    rep = result["report"]
    if result["exit"] == 2:
        return {}, "BLOCKED", ["could not run: " + "; ".join(rep["failures"][:3])]
    adders = {c: n for c, n in rep["cells"].items() if noadder.ADDER_CELL_RE.search(c)}
    carries = [s for s in rep["carry_signatures"]
               if s["verdict"] == "two-word carry"]
    registers = {f"r{i}" for i in range(7)}
    inserted, unlocated = [], []
    for carry in carries:
        bit, carry_bit = carry.get("bit"), carry.get("carry_bit")
        if bit is None or carry_bit is None:
            unlocated.append(carry)
        elif carry_bit < bit and "a" in carry["words"] and registers.intersection(carry["words"]):
            inserted.append(carry)
    unclassified = [f for f in rep["failures"] if f.startswith("unclassified")]
    incomplete = rep["incomplete"]
    summary = {
        "verdict": rep["verdict"], "exit": result["exit"],
        "premapping": rep.get("premapping"),
        "adder_cells": adders,
        "two_word_carries": len(carries),
        "unlocated_carry_signatures": unlocated,
        "carry_witnesses": [
            {k: s[k] for k in ("gate", "cell", "net", "sources", "verdict",
                               "bit", "carry_bit", "words")}
            for s in inserted[:12]],
        "excluded_signatures": rep["excluded_signatures"],
        "cone_ends": len(rep["cones"]),
        "cones_by_class": _classes(rep["cones"]),
        "unclassified": len(unclassified), "incomplete": len(incomplete),
        "failures_first": rep["failures"][:16],
        "failure_count": len(rep["failures"]),
        "adder_cell_instances": [f for f in rep["failures"]
                                 if f.startswith("adder cell")][:8]}
    if name == "adderless":
        if result["exit"] == 0 and rep["verdict"] == "pass" and not carries and not adders:
            return summary, "PASS", []
        return summary, "FAIL", rep["failures"][:8]
    if result["exit"] != 1 or rep["verdict"] != "fail":
        return summary, "FAIL", ["the baseline was not rejected"]
    findings = []
    if any(f.startswith(f"adder cell {cell} (instance ") for cell in adders
           for f in summary["adder_cell_instances"]):
        findings.append(f"adder cells: {adders}")
    if inserted:
        findings.append(f"{len(inserted)} A + register two-word carry signatures")
    if not findings:
        return summary, "FAIL", ["no mapped ADD witness: " + "; ".join(rep["failures"][:4])]
    summary["rejected_for"] = findings
    return summary, "PASS", []


def _classes(cones):
    out = {}
    for c in cones:
        out[c["class"]] = out.get(c["class"], 0) + 1
    return out


def fv_request(path, core, smap, pdk, module, search, traces=None):
    """A klt functional-verification request: the core (RTL or mapped
    netlist) in rtl/adderless_cpu.v's wrapper through verification/tb_cpu.v
    with the PDK's functional cell models, `module` from `search`, the
    state map when the core is mapped, and the directory the agreement
    module writes its traces to."""
    rel = lambda q: os.path.relpath(q, path.parent)  # noqa: E731
    doc = {"sources": [rel(core), rel(REPO / "rtl/adderless_cpu.v"),
                       rel(REPO / "verification/tb_cpu.v"),
                       rel(pdk / "primitives.v"), rel(pdk / f"{fc.LIB}.v")],
           "hdl_toplevel": "tb_cpu", "engine": "icarus",
           "testbench": {"module": module, "search_path": rel(search)},
           "options": {"random_seed": 1, "defines": {"FUNCTIONAL": None}},
           "env": {}}
    if smap is not None:
        doc["env"]["ADDERLESS_STATE_MAP"] = str(smap)
    if traces is not None:
        doc["env"]["ADDERLESS_TRACE_DIR"] = str(traces)
    fc.dump(path, doc)
    return path


def cocotb(klt, env, req, outdir):
    cmd = [str(klt), "functional-verification", str(req), "--outdir",
           str(outdir), "--format", "json"]
    report, _, why = fc.run(cmd, env)
    return report, why


def declared_tests(module, search):
    """Read the decorated tests without importing cocotb or applying its filters."""
    tree = ast.parse((REPO / search / f"{module}.py").read_text())
    return {fn.name for fn in tree.body if isinstance(fn, ast.AsyncFunctionDef)
            and any(isinstance(d, ast.Call) and ast.unparse(d.func) == "cocotb.test"
                    for d in fn.decorator_list)}


def expected_tests(module):
    """Include the shared CPU tests and the program tests registered at import."""
    for variant, spec in VARIANTS.items():
        for name, search in spec["rtl_tests"]:
            if name != module:
                continue
            names = declared_tests(module, search)
            if module.endswith("agreement"):
                programs = (suite.Suite() if variant == "adderless"
                            else agreement_ref.LOADED).programs
                names.update(f"agree_{program}" for program in programs)
            elif variant == "adder-ref":
                names.update(declared_tests("test_cpu", "verification"))
            return names
    raise ValueError(f"unknown suite: {module}")


def tests_of(report):
    return {t["name"]: t["status"] for t in report.get("tests", [])}


def suite_verdict(report, module, must_fail=()):
    """Require a complete, unique inventory and the expected result of each test."""
    tests = tests_of(report)
    if not tests:
        return "BLOCKED", ["no tests ran"]
    expected = expected_tests(module)
    reasons = []
    if set(must_fail) - expected:
        reasons.append(f"missing control targets: {sorted(set(must_fail) - expected)}")
    if len(tests) != len(report["tests"]):
        reasons.append("duplicate test names")
    if expected - tests.keys():
        reasons.append(f"missing tests: {sorted(expected - tests.keys())}")
    if tests.keys() - expected:
        reasons.append(f"unexpected tests: {sorted(tests.keys() - expected)}")
    for name in sorted(expected & tests.keys()):
        want = "failed" if name in must_fail else "passed"
        if tests[name] != want:
            reasons.append(f"{name}: expected {want}, got {tests[name]}")
    if report.get("status") != ("fail" if must_fail else "pass"):
        reasons.append(f"unexpected report status: {report.get('status')}")
    return ("FAIL" if reasons else "PASS"), reasons


def control_verdict(report) -> tuple:
    return suite_verdict(report, "test_adder_ref_cpu", ADD_EXPECTING)


def sta_corner(c: dict) -> dict:
    keep = {}
    for key in ("corner", "fmax_mhz", "estimated_power_mw", "power_basis",
                "timing_status", "setup_violation_count",
                "hold_violation_count", "worst_slack_ns", "worst_hold_slack_ns"):
        keep[key] = c.get(key)
    for key in ("worst_setup_path", "worst_hold_path", "clock_slew_setup_path",
                "clock_slew_hold_path", "data_oe_release_path"):
        keep[key] = c.get(key)
    cc = c.get("constraint_completeness") or {}
    keep["unconstrained_endpoints"] = (cc.get("unconstrained_endpoints") or {}).get("count")
    keep["deck_content_hash"] = (c.get("deck") or {}).get("content_hash")
    return keep


def sta_record(report: dict, label: str) -> tuple:
    status, reasons = fc.sta_verdict(report)
    corners = [sta_corner(c) for c in report.get("corners") or []
               if c.get("corner") in fc.CORNERS]
    rec = {"label": label, "load_pf": report["flow_estimates"]["load_pf"],
           "input_transition_ns": report["flow_estimates"]["input_transition_ns"],
           "clock_period_ns": fc.CLOCK_NS, "clock_uncertainty_ns": 0.5,
           "geometry_source": "netlist_estimate", "wire_parasitics": "none",
           "clock_mode": report.get("clock_mode"), "engine": report.get("engine"),
           "engine_version": report.get("engine_version"),
           "corners": corners, "reasons": reasons}
    return rec, status, reasons


def write_sim_traces(v, tdir):
    """The simulator's trace files for the variant's agreement suite."""
    loaded = agreement_ref.LOADED if v == "adder-ref" else suite.Suite()
    records = agreement_ref.sim_records if v == "adder-ref" else traces.sim_records
    for program in loaded.programs.values():
        traces.write(tdir, program.name, "sim", records(program))


def trace_verdicts(v, tdir):
    """Compare both sides with the committed traces for every program."""
    if v == "adderless":
        st, reasons, rows = traces.verify(tdir, suite.TRACES, list(suite.Suite().programs))
        return ("BLOCKED" if st == "NOT_RUN" else st), reasons, {"rows": rows}
    loaded = agreement_ref.LOADED
    st1, r1, rows1 = traces.verify(tdir, suite.TRACES, loaded.shared)
    st2, r2, rows2 = traces.verify(tdir, agreement_ref.TRACES, loaded.add)
    statuses = ["BLOCKED" if s == "NOT_RUN" else s for s in (st1, st2)]
    return fc.worse(*statuses), r1 + r2, {"shared_rows": rows1, "add_rows": rows2}


def simulate(klt, env, v, core, pdk, sdir, smap=None):
    """Use the same admission gate for RTL and hold-repaired netlists."""
    sdir.mkdir(parents=True, exist_ok=True)
    info = {"tests": {}}
    status, reasons = "PASS", []
    for module, search in VARIANTS[v]["rtl_tests"]:
        tdir = None
        if module.endswith("agreement"):
            tdir = sdir / "traces"
            write_sim_traces(v, tdir)
        req = fv_request(sdir / f"request-{module}.json", core, smap, pdk,
                         module, REPO / search, tdir)
        report, why = cocotb(klt, env, req, sdir / f"run-{module}")
        if report is None:
            status = "BLOCKED"
            reasons.append(f"{module}: {why}")
            continue
        info["tests"][module] = tests_of(report)
        verdict, errors = suite_verdict(report, module)
        status = fc.worse(status, verdict)
        reasons.extend(f"{module}: {error}" for error in errors)
    if status == "PASS":
        status, reasons, rows = trace_verdicts(v, sdir / "traces")
        info.update(rows)
    return status, info, reasons


def summarize(records: dict) -> dict:
    """Keep frequency estimates independent of fixed-period setup paths."""
    def delta(a, b):
        d = a - b
        return {"adderless": a, "adder-ref": b, "delta": d,
                "percent": None if b == 0 else round(100.0 * d / b, 1)}

    def compare(fn):
        return delta(*(fn(records[v]) for v in ORDER))

    def estimate(corner, metric):
        value = corner.get(metric)
        if not fc.number(value):
            raise ValueError(f"{corner.get('corner', 'ABC')}: missing {metric}")
        return value

    out = {}
    for stage in ("synth", "hold"):
        out[f"cells_{stage}"] = compare(lambda r: r[stage]["instance_count"])
        out[f"area_um2_{stage}"] = compare(lambda r: r[stage]["cell_area_summed_um2"])

    def power(r):
        for c in r["sta-max"]["corners"]:
            if c["corner"] == NOMINAL:
                return estimate(c, "estimated_power_mw")
        raise ValueError(f"missing nominal view {NOMINAL}")

    out["power_mw_nominal_max_load"] = compare(power)

    def lowest(v, key):
        corners = records[v][key]["corners"]
        c = min(corners, key=lambda c: estimate(c, "fmax_mhz"))
        return {"view": c["corner"], "electrical": key, "fmax_mhz": c["fmax_mhz"]}

    freq = {}
    for key in ("sta-max", "sta-min"):
        views = {v: lowest(v, key) for v in ORDER}
        out[f"fmax_mhz_{key}"] = delta(*(views[v]["fmax_mhz"] for v in ORDER))
        for v in ORDER:
            if v not in freq or views[v]["fmax_mhz"] < freq[v]["fmax_mhz"]:
                freq[v] = views[v]
    freq["fmax_mhz"] = delta(*(freq[v]["fmax_mhz"] for v in ORDER))
    out["fmax_estimate"] = freq
    out["abc_critical_path_ps"] = compare(
        lambda r: estimate(r["synth"]["abc_timing"] or {}, "critical_path_ps"))
    out["hold_slack_ns_min"] = compare(
        lambda r: min(c["worst_hold_slack_ns"] for key in ("sta-max", "sta-min")
                      for c in r[key]["corners"]))
    return out


def delta_text(d: dict, unit: str = "", digits: int = 4) -> str:
    pct = "undefined (reference is zero)" if d["percent"] is None else f"{d['percent']:+.1f}%"
    return (f"{round(d['adderless'], digits)}{unit} vs {round(d['adder-ref'], digits)}{unit}: "
            f"{round(d['delta'], digits):+}{unit} ({pct})")


def markdown(rec: dict) -> str:
    s = rec["summary"]
    L = ["# With-adder comparison: adderless minus adder-ref (DR-0006 row 11)",
         "",
         "Generated by `flow/flow_compare.py` from `adder-ref-comparison.json`;",
         "regenerate with `make compare-write`, check with `make compare`.",
         "Deltas are **adderless minus adder-ref**. Percent uses the reference",
         "value as the denominator and is undefined when that value is zero.",
         "",
         "**These are pre-layout estimates.** Cell area is summed from the",
         "`tt_025C_5v00` Liberty view; timing is `klt sta` netlist estimate with",
         "zero wire delay and an ideal 100 ns clock under the DR-0006 interface",
         "budgets; power is OpenROAD's estimate at engine-default activity and",
         "estimate-only parasitics. An STA fmax is not a demonstrated clock",
         "meeting setup and hold; DR-0006 measures row 10 on the routed outline.",
         "",
         "## Cells and area",
         "",
         "| Metric | adderless | adder-ref | delta | % |",
         "|---|---:|---:|---:|---:|"]
    for key, what in (("cells_synth", "Cells, as synthesized"),
                      ("cells_hold", "Cells, after hold repair"),
                      ("area_um2_synth", "Summed cell area as synthesized (um2)"),
                      ("area_um2_hold", "Summed cell area after hold repair (um2)")):
        d = s[key]
        L.append(f"| {what} | {round(d['adderless'], 1)} | {round(d['adder-ref'], 1)} | "
                 f"{round(d['delta'], 1):+} | {d['percent']} |")
    L += ["", "Both cores: same library, mapping boundary, constraints and hold",
          "repair; only the product's `addf`/`addh` exclusion is lifted for the",
          "baseline. The baseline's INC/DEC/CMP logic is the product's text;",
          "DR-0006 lets synthesis collapse it onto the adder where it chooses.",
          "", "## Timing and power (netlist estimates at 100 ns)", "",
          "| Build | Lowest fmax estimate (MHz) | View | Worst hold slack (ns) | Power at tt, 50 fF (mW) |",
          "|---|---:|---|---:|---:|"]
    for v in ORDER:
        freq = s["fmax_estimate"][v]
        L.append(f"| {v} | {freq['fmax_mhz']} | {freq['view']} ({freq['electrical']}) | "
                 f"{s['hold_slack_ns_min'][v]} | {s['power_mw_nominal_max_load'][v]} |")
    L += ["", f"Lowest fmax estimate: {delta_text(s['fmax_estimate']['fmax_mhz'], ' MHz')}.",
          "The setup paths below are the worst paths at the fixed 100 ns period.",
          "The fmax estimates have no associated path report.",
          f"ABC's own critical-path estimate at synthesis (no constraints, before hold "
          f"repair): {delta_text(s['abc_critical_path_ps'], ' ps')}.",
          f"Power at the nominal view, maximum-load endpoint: {delta_text(s['power_mw_nominal_max_load'], ' mW')}.",
          "Recorded timing misses", ""]
    for v in ORDER:
        for key in ("sta-max", "sta-min"):
            misses = rec[v][key]["reasons"]
            if misses:
                L.append(f"- {v} {key}: " + "; ".join(misses))
    if not any(rec[v][k]["reasons"] for v in ORDER for k in ("sta-max", "sta-min")):
        L.append("- none: every view meets setup, hold and OUT release at both endpoints")
    L += ["", "Per view:", "",
          "| Build | Endpoint | View | fmax (MHz) | Worst setup path (slack ns) | Worst hold path (slack ns) | Power (mW) |",
          "|---|---|---|---:|---|---|---:|"]
    for v in ORDER:
        for key in ("sta-max", "sta-min"):
            for c in rec[v][key]["corners"]:
                su, ho = c["worst_setup_path"], c["worst_hold_path"]
                L.append(f"| {v} | {key} | {c['corner']} | {c['fmax_mhz']} | "
                         f"{su.get('startpoint')} -> {su.get('endpoint')} ({su.get('slack_ns')}) | "
                         f"{ho.get('startpoint')} -> {ho.get('endpoint')} ({ho.get('slack_ns')}) | "
                         f"{c['estimated_power_mw'] if c['estimated_power_mw'] is not None else 'unavailable'} |")

    def suite_counts(v, stage):
        info = rec[v][stage]
        directed, agreement = (info["tests"][module] for module, _ in VARIANTS[v]["rtl_tests"])
        if any(status != "passed" for tests in (directed, agreement) for status in tests.values()):
            raise ValueError(f"{v}/{stage}: suite did not pass")
        rows = (f"{info['rows']} rows" if v == "adderless" else
                f"{info['shared_rows']} shared rows and {info['add_rows']} variant rows")
        return f"{len(directed)} directed, {len(agreement)} agreement tests pass. {rows} reproduced"

    L += ["", "## Admission", "",
          "| Check | adderless | adder-ref |", "|---|---|---|"]
    na = {v: rec[v]["noadder"] for v in ORDER}
    ref_na = na["adder-ref"]
    L += [f"| Structural no-adder check (repaired netlist) | {na['adderless']['verdict'].upper()}, exit {na['adderless']['exit']}: no adder cell, {na['adderless']['two_word_carries']} two-word carries, {na['adderless']['cone_ends']} cone ends classified | "
          f"{'rejected' if ref_na['exit'] == 1 else 'NOT REJECTED'}, exit {ref_na['exit']}: {sum(ref_na['adder_cells'].values())} adder cells, "
          f"{ref_na['two_word_carries']} two-word carries, {len(ref_na['premapping']['failures']) if ref_na['premapping'] else 0} pre-mapping findings |",
          f"| RTL | {suite_counts('adderless', 'sim-rtl')} | {suite_counts('adder-ref', 'sim-rtl')} |",
          f"| Mapped netlist | {suite_counts('adderless', 'sim')} | {suite_counts('adder-ref', 'sim')} |"]
    control = rec["adder-ref"]["control"]["tests"]
    failed = sum(status == "failed" for status in control.values())
    L += [f"| Control: product RTL through the baseline's suite | {failed} ADD tests fail, "
          f"{len(control) - failed} shared tests pass | - |",
          "", "## Addition workloads: program bytes and cycles", "",
          "Each program uses the same inputs, port outputs, final A, and expected",
          "final Z. Z indicates a zero result except for `sum1to10`, where",
          "`DEC R6` sets Z when the loop counter reaches zero. Cycles run from",
          "reset to the edge that retires the final OUT. Neither adderless loop",
          "produces the carry-out flag C. `adderless-inc` uses DR-0001's `INC` replacement.",
          "`adderless-carry` is the XOR/AND/SHL carry-propagation loop.", "",
          "Deltas use the `adder-ref` program as the reference. For `dr0006_cases`,",
          "both cores also run the same INC program. The ADD program loads a register",
          "before each sum.", "",
          "| Workload (inputs) | Variant | Bytes | vs ref | Cycles | vs ref | Size and speed vs ref |",
          "|---|---|---:|---:|---:|---:|---|"]
    workloads = rec["workloads"]["results"]
    if not workloads:
        raise ValueError("no workload results")
    for row in workloads:
        ref = row["runs"]["adder-ref"]
        for v, r in sorted(row["runs"].items()):
            db = r["bytes"] - ref["bytes"]
            dc = r["cycles"] - ref["cycles"]
            size = "smaller" if db < 0 else "larger" if db > 0 else "same size"
            speed = "faster" if dc < 0 else "slower" if dc > 0 else "same speed"
            result = "reference" if v == "adder-ref" else f"{size}, {speed}"
            L.append(f"| {row['workload']} ({row['case']}) | {v} | {r['bytes']} | "
                     f"{db:+d} ({_pct(db, ref['bytes'])}) | {r['cycles']} | "
                     f"{dc:+d} ({_pct(dc, ref['cycles'])}) | {result} |")
    L += ["", "Mapped ADD witnesses", ""]
    if ref_na["carry_witnesses"]:
        L += ["The checker finds conditional carry signatures with other cone inputs",
              "held fixed. The pattern allows inversions and describes the restricted",
              "Boolean cone independently of instruction execution.", ""]
    for instance in ref_na["adder_cell_instances"]:
        L.append(f"- `{instance}`")
    for carry in ref_na["carry_witnesses"][:3]:
        x, y, u, v = carry["sources"]
        L.append(f"- Gate `{carry['gate']}` on `{carry['net']}` has the conditional "
                 f"signature `{x} ^ {y} ^ ({u} & {v})`.")
    L += ["", "Shared workload inputs, outputs and final A and Z", ""]
    for row in workloads:
        ref = row["runs"]["adder-ref"]
        L.append(f"- **{row['workload']}** ({row['case']}): {row['what']}; inputs {ref['inputs']}; "
                 f"outputs (port, byte) {ref['outputs']}; A=0x{ref['a']:02X} Z={ref['z']}")
    L += ["", "## Provenance", "",
          f"- Source revision: product core `{rec['adderless']['synth']['core_sha256'][:12]}`, "
          f"baseline core (derived by `variants/adder_ref/generate.py`) `{rec['adder-ref']['synth']['core_sha256'][:12]}`",
          f"- Netlists, as synthesized / hold-repaired: adderless `{rec['adderless']['synth']['netlist_sha256'][:12]}` / "
          f"`{rec['adderless']['hold']['netlist_sha256'][:12]}`; adder-ref `{rec['adder-ref']['synth']['netlist_sha256'][:12]}` / "
          f"`{rec['adder-ref']['hold']['netlist_sha256'][:12]}`",
          f"- Requests: `{rec['adderless']['synth']['request']}` (`{rec['adderless']['synth']['request_sha256'][:12]}`), "
          f"`{rec['adder-ref']['synth']['request']}` (`{rec['adder-ref']['synth']['request_sha256'][:12]}`)",
          f"- Library `{fc.LIB}`, PDK {rec['adderless']['synth']['pdk']}; tools: " +
          ", ".join(f"{k} {v}" for k, v in sorted(rec["tool_versions"].items())),
          "- Step verdicts: " + ", ".join(f"{k} {v['verdict']}"
                                        for k, v in sorted(rec["steps"].items())),
          ""]
    return "\n".join(L)


def _pct(d, ref):
    return "n/a" if ref == 0 else f"{100.0 * d / ref:+.1f}%"


# ------------------------------------------------------------------- main
def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--table-only", action="store_true",
                    help="regenerate the table from the committed record; "
                         "runs nothing")
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    args = ap.parse_args(argv)
    # Lock the checkout directory itself, which survives scratch cleanup.
    # Hold the lock through both evidence reads/writes and the full build.
    try:
        fd = os.open(REPO, os.O_RDONLY | os.O_DIRECTORY)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            if args.table_only:
                return regenerate_table()
            return run_comparison(Path(args.venv), args.write)
        finally:
            os.close(fd)
    except (OSError, json.JSONDecodeError) as exc:
        print(f"BLOCKED: {exc}")
        return EXIT["BLOCKED"]


def regenerate_table() -> int:
    table = markdown(json.loads(RECORD.read_text()))
    with tempfile.TemporaryDirectory(dir=TABLE.parent) as tmp:
        staged = Path(tmp) / TABLE.name
        staged.write_text(table)
        staged.replace(TABLE)
    print(f"WROTE {TABLE.relative_to(REPO)}")
    return 0


def run_comparison(venv: Path, write: bool) -> int:
    klt = venv / "bin" / "klt"
    env = dict(os.environ, PDK=fc.PDK_VARIANT)
    pin = fc.load_module("toolchain_pin", REPO / "layout/toolchain_pin.py")
    try:
        problems = pin.check_pin(klt, pin.load_pin(str(REPO)), needed=[
            "synthesize", "functional-verification", "sta"])
    except pin.PinError as exc:
        problems = [str(exc)]
    if problems:
        for p in problems:
            print(f"BLOCKED: toolchain pin: {p}")
        return EXIT["BLOCKED"]
    missing = [b for b in ("yosys", "openroad", "iverilog", "vvp")
               if shutil.which(b) is None]
    if missing:
        print(f"BLOCKED: host engine(s) not on PATH: {', '.join(missing)}")
        return EXIT["BLOCKED"]
    # the baseline must be the derivation of the current product core
    gen = subprocess.run([sys.executable, str(VARIANT / "generate.py")],
                         capture_output=True, text=True)
    if gen.returncode:
        print("BLOCKED: " + gen.stdout.strip())
        return EXIT["BLOCKED"]
    try:
        requests = synthesis_requests()
    except (OSError, ValueError, KeyError, TypeError) as exc:
        print(f"BLOCKED: synthesis requests: {exc}")
        return EXIT["BLOCKED"]
    import workloads
    try:
        pdk = pdk_library(klt, env)
        areas = liberty_areas(pdk)
        models = {n: fc.sha256(pdk / "verilog" / n) for n in
                  ("primitives.v", f"{fc.LIB}.v")}
        deck_hash = "sha256:" + fc.sha256(pdk / "lib" / f"{fc.LIB}__{NOMINAL}.lib")
    except (OSError, ValueError) as exc:
        print(f"BLOCKED: PDK: {exc}")
        return EXIT["BLOCKED"]
    shutil.rmtree(REPO / BUILD, ignore_errors=True)
    (REPO / WORK).mkdir(parents=True)
    vers = fc.versions(klt)
    print("toolchain: " + json.dumps(vers))
    rec = {"schema": "gf180-adderless.adder-ref-comparison/1",
           "tool_versions": vers, "pdk_models_sha256": models,
           "library": fc.LIB, "corners": fc.CORNERS,
           "clock_period_ns": fc.CLOCK_NS, "nominal_view": NOMINAL,
           "steps": {}}

    def step(variant, name_, status, summary=None, reasons=()):
        """Record one step's verdict; `variant` None for a step of both."""
        label = name_ if variant is None else f"{variant}/{name_}"
        rec["steps"][label] = {"verdict": status, "reasons": list(reasons)}
        if summary is not None:
            if variant is None:
                rec[name_] = summary
            else:
                rec.setdefault(variant, {})[name_] = summary
        print(f"{label}: {status}" + ("" if not reasons else
                                      " -- " + "; ".join(map(str, reasons[:3]))))

    def ok(variant, *names):
        return all(rec["steps"][f"{variant}/{n}"]["verdict"] != "BLOCKED" for n in names)

    files = {}
    # synth + hold, both variants
    for v in ORDER:
        s = synth_variant(klt, env, v, requests[v])
        if s["report"] is None:
            step(v, "synth", "BLOCKED", reasons=[s["why"]])
            continue
        summary, reasons = synth_record(v, s, areas, deck_hash)
        step(v, "synth", "PASS" if not reasons else "FAIL", summary, reasons)
        files[v] = s
    if (all(ok(v, "synth") for v in ORDER)
            and rec["adderless"]["synth"]["pdk"] != rec["adder-ref"]["synth"]["pdk"]):
        step("adder-ref", "synth", "FAIL", reasons=["synthesis PDK identities differ"])
    for v in ORDER:
        if not ok(v, "synth"):
            step(v, "hold", "BLOCKED", reasons=["not reached: synthesis BLOCKED"])
            continue
        hr = fc.hold_repair(noadder, files[v]["netlist"], pdk, REPO / WORK / v / "hold")
        if hr["netlist"] is None:
            step(v, "hold", "BLOCKED", reasons=hr["reasons"])
            continue
        files[v]["repaired"], files[v]["sha"] = hr["netlist"], hr["sha"]
        step(v, "hold", hr["status"], hold_record(hr, areas), hr["reasons"])
    # noadder, both variants
    for v in ORDER:
        if not ok(v, "synth", "hold"):
            step(v, "noadder", "BLOCKED", reasons=["not reached"])
            continue
        core = REPO / VARIANTS[v]["core"]
        elab = REPO / WORK / v / "elab.json"
        proc = subprocess.run(
            ["yosys", "-q", "-p", f"read_verilog {core.relative_to(REPO)}; hierarchy -top "
             f"adderless_core; proc; write_json {elab.relative_to(REPO)}"], cwd=REPO,
            capture_output=True, text=True)
        if proc.returncode or not elab.exists():
            step(v, "noadder", "BLOCKED", reasons=[proc.stderr[-300:]])
            continue
        out = REPO / WORK / v / "no-adder.json"
        result = fc.noadder(noadder, files[v]["repaired"], elab, out)
        summary, status, reasons = noadder_record(result, v)
        summary.update(netlist_sha256=files[v]["sha"], core=VARIANTS[v]["core"],
                       control_words=list(fc.CONTROL_WORDS))
        step(v, "noadder", status, summary, reasons)
    for v in ORDER:
        core = REPO / VARIANTS[v]["core"]
        step(v, "sim-rtl", *simulate(klt, env, v, core, pdk / "verilog",
                                      REPO / WORK / v / "rtl"))

    sdir = REPO / WORK / "control"
    sdir.mkdir(parents=True)
    core = REPO / VARIANTS["adderless"]["core"]
    req = fv_request(sdir / "request.json", core, None, pdk / "verilog",
                     "test_adder_ref_cpu", VARIANT)
    report, why = cocotb(klt, env, req, sdir / "run")
    if report is None:
        step("adder-ref", "control", "BLOCKED", reasons=[why])
    else:
        status, reasons = control_verdict(report)
        step("adder-ref", "control", status,
             {"inserted": "the product RTL (0x71-0x77 are SHL) through the "
                          "baseline's CPU suite", "tests": tests_of(report),
              "must_fail": list(ADD_EXPECTING)}, reasons)

    for v in ORDER:
        if not ok(v, "synth", "hold"):
            step(v, "sim", "BLOCKED", reasons=["not reached"])
            continue
        try:
            smap = fc.state_map(noadder, files[v]["netlist"].read_text(),
                                files[v]["log"].read_text())
        except (ValueError, KeyError) as exc:
            step(v, "sim", "BLOCKED", reasons=[f"state map: {exc}"])
            continue
        sdir = REPO / WORK / v / "mapped"
        smap_path = sdir / "state-map.json"
        fc.dump(smap_path, smap)
        status, info, reasons = simulate(klt, env, v, files[v]["repaired"],
                                         pdk / "verilog", sdir, smap_path)
        info.update(netlist_sha256=files[v]["sha"], state_map_sha256=fc.sha256(smap_path),
                    state_map_from_netlist_sha256=fc.sha256(files[v]["netlist"]),
                    state_register_one_hot=smap["state"]["one_hot"])
        step(v, "sim", status, info, reasons)
    # sta, both endpoints
    for v in ORDER:
        if not ok(v, "synth", "hold"):
            for key in ("sta-max", "sta-min"):
                step(v, key, "BLOCKED", reasons=["not reached"])
            continue
        for label, load_pf, slew in fc.STA_VIEWS:
            sdir = REPO / WORK / v / f"sta-{label}"
            sdir.mkdir(parents=True)
            req = fc.sta_request(sdir / "request.json", files[v]["repaired"], load_pf, slew)
            cmd = [str(klt), "sta", str(req), "--pdk", fc.PDK_VARIANT, "--format", "json"]
            report, _, why = fc.run(cmd, env)
            if report is None:
                step(v, "sta-" + label, "BLOCKED", reasons=[why])
                continue
            for corner in report.get("corners") or []:
                fc.drop(corner, ["engine_log"])
                if corner.get("corner") in fc.CORNERS:
                    corner.update(fc.release_path(corner["corner"], files[v]["repaired"],
                                                  pdk, sdir, load_pf, slew))
            report["flow_estimates"] = {"load_pf": load_pf, "input_transition_ns": slew}
            rec_, status, reasons = sta_record(report, "sta-" + label)
            rec_["netlist_sha256"] = files[v]["sha"]
            step(v, "sta-" + label, status, rec_, reasons)
    # workloads
    try:
        wl = workloads.results()
        step(None, "workloads", "PASS", {"results": wl})
    except Exception as exc:  # a disagreement or an assembler error
        step(None, "workloads", "BLOCKED", reasons=[f"{type(exc).__name__}: {exc}"])
    return finish(rec, write)


def _scrub(rec: dict) -> dict:
    return json.loads(json.dumps(rec).replace(str(REPO) + "/", ""))


def finish(rec, write):
    """Publish only a complete comparison. Measured timing misses remain evidence."""
    steps = rec["steps"]
    stages = ("synth", "hold", "noadder", "sim-rtl", "sim", "sta-max", "sta-min")
    required = {f"{v}/{step}" for v in ORDER for step in stages}
    required.update(("adder-ref/control", "workloads"))
    try:
        rank = max((RANK[s["verdict"]] for s in steps.values()), default=EXIT["BLOCKED"])
        if steps.keys() != required or rank == EXIT["BLOCKED"]:
            raise ValueError("incomplete comparison")
        if any(s["verdict"] == "FAIL" and name.split("/")[-1] not in
               ("hold", "sta-max", "sta-min") for name, s in steps.items()):
            print("FAIL: admission failed; evidence preserved")
            fc.dump(REPO / BUILD / "failed.json", _scrub(rec))
            return EXIT["FAIL"]
        for v in ORDER:
            for name in stages:
                if not rec[v][name]:
                    raise ValueError(f"missing {v}/{name} record")
        rec["summary"] = summarize(rec)
        record = json.dumps(_scrub(rec), indent=1, sort_keys=True, allow_nan=False) + "\n"
        table = markdown(json.loads(record))
        if write:
            publish(record, table)
            print(f"WROTE {RECORD.relative_to(REPO)} and {TABLE.relative_to(REPO)}")
        else:
            rank = check(record, table, rank)
    except (OSError, ValueError, KeyError, TypeError, IndexError, AttributeError) as exc:
        print(f"BLOCKED: {exc}")
        fc.dump(REPO / BUILD / "blocked.json", _scrub(rec))
        return EXIT["BLOCKED"]
    print("compare: " + ["PASS", "FAIL", "BLOCKED"][rank])
    return rank


def publish(record, table):
    """Under the checkout lock, stage both files before replacing either."""
    with tempfile.TemporaryDirectory(dir=RECORD.parent) as tmp:
        staged = Path(tmp)
        new_record, new_table = staged / RECORD.name, staged / TABLE.name
        new_record.write_text(record)
        new_table.write_text(table)
        old_table = staged / "old-table"
        if TABLE.exists():
            shutil.copyfile(TABLE, old_table)
        new_table.replace(TABLE)
        try:
            new_record.replace(RECORD)
        except OSError:
            if old_table.exists():
                old_table.replace(TABLE)
            else:
                TABLE.unlink()
            raise


def check(record, table, rank):
    """Check both committed files against the same fresh record."""
    for path, fresh in ((RECORD, record), (TABLE, table)):
        committed = path.read_text()
        if committed != fresh:
            rank = max(rank, EXIT["FAIL"])
            if path == RECORD:
                diffs = fc.diff_paths(json.loads(committed), json.loads(fresh))
                print(f"{path.name}: committed evidence FAILS to reproduce at "
                      + ", ".join(diffs[:10]))
            else:
                print(f"{path.name}: committed table FAILS to reproduce")
    return rank


if __name__ == "__main__":
    sys.exit(main())

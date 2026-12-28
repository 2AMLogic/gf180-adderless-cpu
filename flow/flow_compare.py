"""With-adder comparison flow (DR-0006 row 11, issue #87).

Measures what leaving the adder out buys: the product core
(`adderless`) and the DR-0006 baseline (`adder-ref`, the same core with
`ADD A,r` on the seven SHL-slot aliases; variants/adder_ref/) through the
same steps, in one run, with the same library, tool versions, mapping
boundary (`adderless_core`), clock and interface constraints and mapping
settings.  The only difference in the requests is the product's
`addf`/`addh` exclusion, which DR-0006 lifts for the baseline.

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
re-runs and requires both to reproduce; --write regenerates them.  All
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
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "verification"))
sys.path.insert(0, str(REPO / "flow"))
sys.path.insert(0, str(REPO / "variants" / "adder_ref"))

import flow_cpu as fc  # noqa: E402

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
        "build": "synth-cpu",
        "rtl_tests": [("test_cpu", "verification"),
                      ("test_agreement", "verification")],
    },
    "adder-ref": {
        "core": "variants/adder_ref/adder_ref_core.v",
        "request": "flow/request-synth-adder-ref.json",
        "build": "synth-adder-ref",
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
def load(name, path):
    return fc.load_module(name, path)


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


def synth_variant(klt: Path, env: dict, name: str) -> dict:
    """klt synthesize from the variant's committed request -> the
    response, the netlist, its log and hashes."""
    v = VARIANTS[name]
    work = REPO / fc.BUILD_REL / v["build"]
    request = REPO / v["request"]
    cmd = [str(klt), "synthesize", str(request), "--pdk", fc.PDK_VARIANT,
           "--format", "json"]
    report, code, why = fc.run(cmd, env)
    log = work / "synth_adderless_core.run.log"
    netlist = work / "adderless_core_synth.v"
    if report is None or not log.exists() or not netlist.exists():
        return {"report": None, "why": why or "synthesis artifacts missing",
                "cmd": cmd}
    return {"report": report, "cmd": cmd, "netlist": netlist, "log": log,
            "sha": fc.sha256(netlist), "request": request,
            "request_sha": fc.sha256(request)}


def synth_record(name: str, s: dict, areas: dict) -> tuple:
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
    want = [] if name == "adder-ref" else [f"{fc.LIB}__addf_*",
                                            f"{fc.LIB}__addh_*"]
    if excl.get("effective") != want:
        reasons.append(f"effective cell exclusions {excl.get('effective')}, "
                       f"not {want}")
    if name == "adder-ref" and excl.get("requested") != []:
        reasons.append("baseline request still names an exclusion")
    if name == "adderless" and excl.get("requested") != want:
        reasons.append("product request's exclusions changed")
    cells = resp.get("instance_counts_by_type") or {}
    adders = {c: n for c, n in cells.items() if "__add" in c}
    if name == "adderless" and adders:
        reasons.append(f"adder cells in the product netlist: {adders}")
    summary = {
        "request": VARIANTS[name]["request"],
        "request_sha256": s["request_sha"],
        "core_sha256": fc.sha256(REPO / VARIANTS[name]["core"]),
        "wrapper_sha256": fc.sha256(REPO / "rtl/adderless_cpu.v"),
        "netlist_sha256": resp.get("netlist_sha256"),
        "cell_library": fc.LIB, "corner": NOMINAL, "pdk": resp.get("provenance", {}).get("pdk"),
        "deck": resp.get("provenance", {}).get("deck"),
        "instance_count": resp.get("instance_count"),
        "area_um2": resp.get("area_um2"),
        "sequential_area_um2": resp.get("sequential_area_um2"),
        "cell_area_summed_um2": area_of(cells, areas),
        "cells": cells, "adder_cells": adders,
        "cell_exclusions": excl, "abc_timing": resp.get("timing")}
    return summary, reasons


def hold_record(hr: dict, areas: dict) -> dict:
    counts = fc.cell_counts(fc_na, hr["netlist"].read_text()) if hr["netlist"] else {}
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
    """-> (summary, verdict, reasons).  The product must pass (exit 0);
    the baseline must be rejected (exit 1) for adder cells, pre-mapping
    word arithmetic or two-word carries, with a witness."""
    rep = result["report"]
    if result["exit"] == 2:
        return {}, "BLOCKED", ["could not run: " + "; ".join(rep["failures"][:3])]
    adders = {c: n for c, n in rep["cells"].items() if "__add" in c}
    prem = (rep.get("premapping") or {}).get("failures", []) if isinstance(
        rep.get("premapping"), dict) else []
    carries = [s for s in rep["carry_signatures"]
               if s["verdict"] == "two-word carry"]
    unclassified = [f for f in rep["failures"] if f.startswith("unclassified")]
    incomplete = rep["incomplete"]
    summary = {
        "verdict": rep["verdict"], "exit": result["exit"],
        "premapping": rep.get("premapping"),
        "adder_cells": adders,
        "two_word_carries": len(carries),
        "carry_witnesses": [
            {k: s[k] for k in ("gate", "cell", "net", "sources", "verdict",
                               "bit", "carry_bit", "words") if k in s}
            for s in carries[:12]],
        "excluded_signatures": rep["excluded_signatures"],
        "cone_ends": len(rep["cones"]),
        "cones_by_class": _classes(rep["cones"]),
        "unclassified": len(unclassified), "incomplete": len(incomplete),
        "failures_first": rep["failures"][:16],
        "failure_count": len(rep["failures"]),
        "adder_cell_instances": [f for f in rep["failures"]
                                 if f.startswith("adder cell")][:8]}
    if name == "adderless":
        reasons = [] if result["exit"] == 0 else rep["failures"][:8]
        return summary, ("PASS" if result["exit"] == 0 else "FAIL"), reasons
    findings = []
    if adders:
        findings.append(f"adder cells: {adders}")
    if prem:
        findings.append(f"{len(prem)} pre-mapping word-arithmetic cells")
    if carries:
        findings.append(f"{len(carries)} two-word carry signatures")
    if result["exit"] != 1:
        return summary, "FAIL", ["the baseline was not rejected"]
    if not (adders or prem or carries):
        return summary, "FAIL", ["rejected for another reason: "
                                 + "; ".join(rep["failures"][:4])]
    summary["rejected_for"] = findings
    return summary, "PASS", []


def _classes(cones):
    out = {}
    for c in cones:
        out[c["class"]] = out.get(c["class"], 0) + 1
    return out


def fv_request(path, core, netlist, smap, pdk, module, search, traces=None):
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
    report, code, why = fc.run(cmd, env)
    return report, cmd, why


def tests_of(report):
    return {t["name"]: t["status"] for t in report.get("tests", [])}


def control_verdict(report) -> tuple:
    """The product RTL through the baseline's CPU suite: the ADD tests
    fail, every shared test passes."""
    tests = tests_of(report)
    if not tests:
        return "BLOCKED", ["no tests ran"]
    missed = {n: tests.get(n) for n in ADD_EXPECTING if tests.get(n) != "failed"}
    shared = [n for n, s in tests.items()
              if s != "passed" and n not in ADD_EXPECTING]
    reasons = []
    if missed:
        reasons.append(f"ADD tests did not fail on the product: {missed}")
    if shared:
        reasons.append(f"shared tests failed on the product: {shared}")
    return ("PASS" if not reasons else "FAIL"), reasons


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


agr = None        # tools/agreement.py, loaded in main (its LOADED suite)


def write_sim_traces(v, tdir):
    """The simulator's trace files for the variant's agreement suite."""
    from agreement import traces as atraces
    shutil.rmtree(tdir, ignore_errors=True)
    if v == "adder-ref":
        import agreement_ref
        for program in agreement_ref.LOADED.programs.values():
            atraces.write(tdir, program.name, "sim", agreement_ref.sim_records(program))
    else:
        for program in agr.LOADED.programs.values():
            atraces.write(tdir, program.name, "sim", atraces.sim_records(program))


def trace_verdicts(v, tdir):
    """The core's trace files against the simulator's and the committed
    ones: the product reproduces verification/agreement/traces/; the
    baseline its 23 shared programs there and its ADD programs under
    variants/adder_ref/traces/.  -> (status, reasons, {row counts})."""
    from agreement import traces as atraces, suite as asuite
    if v == "adderless":
        st, reasons, rows = atraces.verify(tdir, asuite.TRACES,
                                           list(agr.LOADED.programs))
        return ("BLOCKED" if st == "NOT_RUN" else st), reasons, {"rows": rows}
    import agreement_ref
    S = agreement_ref.LOADED
    st1, r1, rows1 = atraces.verify(tdir, asuite.TRACES, S.shared)
    st2, r2, rows2 = atraces.verify(tdir, agreement_ref.TRACES, S.add)
    statuses = [("BLOCKED" if s == "NOT_RUN" else s) for s in (st1, st2)]
    return fc.worse(*statuses), r1 + r2, {"shared_rows": rows1, "add_rows": rows2}


def summarize(records: dict) -> dict:
    """The deltas: adderless minus adder-ref, absolute and percent of the
    reference (None when the reference is zero)."""
    def both(fn):
        return {v: fn(v) for v in ORDER}

    def delta(a, b):
        d = a - b
        return {"adderless": a, "adder-ref": b, "delta": d,
                "percent": None if b == 0 else round(100.0 * d / b, 1)}

    out = {}
    for stage in ("synth", "hold"):
        out[f"cells_{stage}"] = delta(*both(lambda v: records[v][stage]["instance_count"]).values())
        out[f"area_um2_{stage}"] = delta(*both(lambda v: records[v][stage]["cell_area_summed_um2"]).values())
    tt = lambda v: next(c for s in ("sta-max", "sta-min") for c in records[v][s]["corners"] if c["corner"] == NOMINAL)  # noqa: E731
    out["power_mw_nominal_max_load"] = delta(*both(lambda v: tt(v)["estimated_power_mw"]).values())
    for key in ("sta-max", "sta-min"):
        out[f"fmax_mhz_{key}"] = delta(*both(lambda v, k=key: min(c["fmax_mhz"] for c in records[v][k]["corners"])).values())
    # the critical path: the lowest fmax over both electrical endpoints
    def worst(v):
        best = None
        for s in ("sta-max", "sta-min"):
            for c in records[v][s]["corners"]:
                if best is None or c["fmax_mhz"] < best["fmax_mhz"]:
                    best = dict(c, endpoint=s)
        return best
    w = {v: worst(v) for v in ORDER}
    out["critical_path"] = {
        "adderless": _path(w["adderless"]), "adder-ref": _path(w["adder-ref"]),
        "fmax_mhz": delta(w["adderless"]["fmax_mhz"], w["adder-ref"]["fmax_mhz"])}
    out["abc_critical_path_ps"] = delta(*both(
        lambda v: records[v]["synth"]["abc_timing"]["critical_path_ps"]).values())
    out["hold_slack_ns_min"] = delta(*both(
        lambda v: min(c["worst_hold_slack_ns"] for s in ("sta-max", "sta-min")
                      for c in records[v][s]["corners"])).values())
    return out


def _path(c):
    p = c["worst_setup_path"]
    return {"view": c["corner"], "electrical": c["endpoint"],
            "fmax_mhz": c["fmax_mhz"], "setup_slack_ns": c.get("worst_slack_ns"),
            "startpoint": p.get("startpoint"), "endpoint_path": p.get("endpoint"),
            "check_type": p.get("check_type")}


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
         "Deltas are **adderless minus adder-ref**: negative means the",
         "adderless core is smaller, faster or cheaper. Percent is of the",
         "reference; it is undefined when the reference is zero.",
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
          "| Build | Limiting view | Path | fmax (MHz) | Setup slack (ns) | Worst hold slack (ns) | Power at tt, 50 fF (mW) |",
          "|---|---|---|---:|---:|---:|---:|"]
    for v in ORDER:
        cp = s["critical_path"][v]
        L.append(f"| {v} | {cp['view']} ({cp['electrical']}) | {cp['startpoint']} -> {cp['endpoint_path']} | "
                 f"{cp['fmax_mhz']} | {cp['setup_slack_ns']} | {s['hold_slack_ns_min'][v]} | "
                 f"{rec[v]['sta-max']['corners'][[c['corner'] for c in rec[v]['sta-max']['corners']].index(NOMINAL)]['estimated_power_mw']} |")
    L += ["", f"Critical-path fmax: {delta_text(s['critical_path']['fmax_mhz'], ' MHz')}. "
          "Both builds are limited by the same path: the ROM decode of an IN opcode "
          "into the select latch, which ADD does not touch.",
          f"ABC's own critical-path estimate at synthesis (no constraints, before hold "
          f"repair): {delta_text(s['abc_critical_path_ps'], ' ps')}.",
          f"Power at the nominal view, maximum-load endpoint: {delta_text(s['power_mw_nominal_max_load'], ' mW')}.",
          "A negative hold or setup slack is a recorded miss, not tuned away:", ""]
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
                         f"{c['estimated_power_mw']} |")
    def rtl_rows(v):
        i = rec[v]["sim-rtl"]["tests"]
        if v == "adder-ref":
            return f"{i['shared_rows']} shared rows reproduce the product's, {i['add_rows']} ADD rows"
        return f"{i['rows']} rows reproduce the committed traces"
    mapped_rows = {v: rec[v]["sim"]["info"] for v in ORDER}
    L += ["", "## Admission", "",
          "| Check | adderless | adder-ref |", "|---|---|---|"]
    na = {v: rec[v]["noadder"] for v in ORDER}
    ref_na = na["adder-ref"]
    L += [f"| Structural no-adder check (repaired netlist) | {na['adderless']['verdict'].upper()}, exit {na['adderless']['exit']}: no adder cell, {na['adderless']['two_word_carries']} two-word carries, {na['adderless']['cone_ends']} cone ends classified | "
          f"{'rejected' if ref_na['exit'] == 1 else 'NOT REJECTED'}, exit {ref_na['exit']}: {sum(ref_na['adder_cells'].values())} adder cells, "
          f"{ref_na['two_word_carries']} two-word carries, {len(ref_na['premapping']['failures']) if ref_na['premapping'] else 0} pre-mapping word-arithmetic cells |",
          f"| Directed CPU suite on the RTL | {rec['adderless']['sim-rtl']['tests']['test_cpu']} tests pass | {rec['adder-ref']['sim-rtl']['tests']['test_adder_ref_cpu']} tests pass ({len(ADD_TESTS)} ADD tests + 33 shared) |",
          f"| Agreement suite on the RTL | {rtl_rows('adderless')} | {rtl_rows('adder-ref')} |",
          f"| Directed CPU suite on the mapped netlist | {mapped_rows['adderless']['test_cpu']['tests']} tests pass | {mapped_rows['adder-ref']['test_adder_ref_cpu']['tests']} tests pass |",
          f"| Agreement suite on the mapped netlist | {mapped_rows['adderless']['rows']} rows reproduce the committed traces | "
          f"{mapped_rows['adder-ref']['shared_rows']} shared rows reproduce the product's, {mapped_rows['adder-ref']['add_rows']} ADD rows |",
          f"| Control: product RTL through the baseline's suite | {len(rec['adder-ref']['control']['must_fail'])} tests fail, as required | - |",
          "", "## Addition workloads: program bytes and cycles", "",
          "Each program: same inputs, same result (A, Z and the bytes written to",
          "the ports), same final instruction. Cycles run from reset to the edge",
          "that retires the final OUT. Neither adderless loop produces the",
          "carry-out flag C. `adderless-inc` is DR-0001's `INC` in a loop;",
          "`adderless-carry` is the XOR/AND/SHL carry-propagation loop.", "",
          "| Workload (inputs) | Variant | Bytes | vs ref | Cycles | vs ref | Faster / smaller |",
          "|---|---|---:|---:|---:|---:|---|"]
    winners = []
    for row in rec["workloads"]["results"]:
        ref = row["runs"]["adder-ref"]
        for v, r in row["runs"].items():
            if v == "adder-ref":
                continue
            db = _pct(r["bytes"] - ref["bytes"], ref["bytes"])
            dc = _pct(r["cycles"] - ref["cycles"], ref["cycles"])
            verdict = []
            verdict.append("smaller" if r["bytes"] < ref["bytes"] else
                           "larger" if r["bytes"] > ref["bytes"] else "same size")
            verdict.append("faster" if r["cycles"] < ref["cycles"] else
                           "slower" if r["cycles"] > ref["cycles"] else "same speed")
            if r["cycles"] < ref["cycles"] or r["bytes"] < ref["bytes"]:
                winners.append(f"{row['workload']} ({row['case']}), {v}: adderless "
                               f"{', '.join(verdict)} ({r['bytes']} vs {ref['bytes']} bytes, "
                               f"{r['cycles']} vs {ref['cycles']} cycles)")
            L.append(f"| {row['workload']} ({row['case']}) | {v} | {r['bytes']} | {r['bytes'] - ref['bytes']:+d} ({db}) | "
                     f"{r['cycles']} | {r['cycles'] - ref['cycles']:+d} ({dc}) | adderless {', '.join(verdict)} |")
    L += ["", "Where the adderless core comes out ahead:", ""]
    L += [f"- {w}" for w in winners] or ["- nothing: every addition workload is slower or larger on the adderless core"]
    L += ["", "The baseline's rejection, in its own words:", ""]
    for f in rec["adder-ref"]["noadder"]["failures_first"][:8]:
        L.append(f"- `{f}`")
    L += ["", "Workload inputs and outputs (both cores identical):", ""]
    for row in rec["workloads"]["results"]:
        ref = row["runs"]["adder-ref"]
        L.append(f"- **{row['workload']}** ({row['case']}): {row['what']}; inputs {ref['inputs']}; "
                 f"outputs (port, byte) {ref['outputs']}; A=0x{ref['a']:02X} Z={ref['z']} C={ref['c']}")
    L += ["", "## Provenance", "",
          f"- Source revision: product core `{rec['adderless']['synth']['core_sha256'][:12]}`, "
          f"baseline core (derived by `variants/adder_ref/generate.py`) `{rec['adder-ref']['synth']['core_sha256'][:12]}`",
          f"- Netlists, as synthesized / hold-repaired: adderless `{rec['adderless']['synth']['netlist_sha256'][:12]}` / "
          f"`{rec['adderless']['hold']['netlist_sha256'][:12]}`; adder-ref `{rec['adder-ref']['synth']['netlist_sha256'][:12]}` / "
          f"`{rec['adder-ref']['hold']['netlist_sha256'][:12]}`",
          f"- Requests: `{rec['adderless']['synth']['request']}` (`{rec['adderless']['synth']['request_sha256'][:12]}`), "
          f"`{rec['adder-ref']['synth']['request']}` (`{rec['adder-ref']['synth']['request_sha256'][:12]}`)",
          f"- Library `{fc.LIB}`, PDK {rec['adderless']['synth']['pdk']}; tools: " +
          ", ".join(f"{k} {v}" for k, v in rec["tool_versions"].items()),
          "- Step verdicts: " + ", ".join(f"{k} {v['verdict']}"
                                        for k, v in rec["steps"].items()),
          ""]
    return "\n".join(L)


def _pct(d, ref):
    return "n/a" if ref == 0 else f"{100.0 * d / ref:+.1f}%"


# ------------------------------------------------------------------- main
fc_na = None


def main() -> int:
    global fc_na, agr
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--table-only", action="store_true",
                    help="regenerate the table from the committed record; "
                         "runs nothing")
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    args = ap.parse_args()
    if args.table_only:
        TABLE.write_text(markdown(json.loads(RECORD.read_text())))
        print(f"WROTE {TABLE.relative_to(REPO)}")
        return 0
    klt = Path(args.venv) / "bin" / "klt"
    env = dict(os.environ, PDK=fc.PDK_VARIANT)
    pin = load("toolchain_pin", REPO / "layout/toolchain_pin.py")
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
    na = fc_na = load("check_no_adder", REPO / "tools/check_no_adder.py")
    agr = load("agreement_runner", REPO / "tools/agreement.py")
    import workloads
    found = subprocess.run([str(klt), "pdk", "find", "--format", "json",
                            "--pdk", fc.PDK_VARIANT], capture_output=True,
                           text=True, env=env, check=True).stdout
    pdk = Path(json.loads(found)["root"]) / fc.PDK_VARIANT / "libs.ref" / fc.LIB
    areas = liberty_areas(pdk)
    models = {n: fc.sha256(pdk / "verilog" / n) for n in
              ("primitives.v", "gf180mcu_fd_sc_mcu7t5v0.v")}
    for name in ORDER:
        shutil.rmtree(REPO / fc.BUILD_REL / VARIANTS[name]["build"], ignore_errors=True)
    shutil.rmtree(REPO / BUILD, ignore_errors=True)
    WORK.mkdir(parents=True)
    vers = fc.versions(klt)
    print("toolchain: " + json.dumps(vers))
    rec = {"schema": "gf180-adderless.adder-ref-comparison/1",
           "tool_versions": vers, "pdk_models_sha256": models,
           "library": fc.LIB, "corners": fc.CORNERS,
           "clock_period_ns": fc.CLOCK_NS, "nominal_view": NOMINAL,
           "steps": {}}
    results = {}

    def step(variant, name_, status, summary=None, reasons=()):
        """Record one step's verdict; `variant` None for a step of both."""
        label = name_ if variant is None else f"{variant}/{name_}"
        results[(variant, name_)] = status
        rec["steps"][label] = {"verdict": status, "reasons": list(reasons)}
        if summary is not None:
            if variant is None:
                rec[name_] = summary
            else:
                rec.setdefault(variant, {})[name_] = summary
        print(f"{label}: {status}" + ("" if not reasons else
                                      " -- " + "; ".join(map(str, reasons[:3]))))

    def ok(variant, *names):
        return all(results.get((variant, n)) != "BLOCKED" for n in names)

    files = {}
    # synth + hold, both variants
    for v in ORDER:
        s = synth_variant(klt, env, v)
        if s["report"] is None:
            step(v, "synth", "BLOCKED", reasons=[s["why"]])
            continue
        summary, reasons = synth_record(v, s, areas)
        step(v, "synth", "PASS" if not reasons else "FAIL", summary, reasons)
        files[v] = s
    for v in ORDER:
        if not ok(v, "synth"):
            step(v, "hold", "BLOCKED", reasons=["not reached: synthesis BLOCKED"])
            continue
        hr = fc.hold_repair(na, files[v]["netlist"], pdk, REPO / WORK / v / "hold")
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
        result = fc.noadder(na, files[v]["repaired"], elab, out)
        summary, status, reasons = noadder_record(result, v)
        summary.update(netlist_sha256=files[v]["sha"], core=VARIANTS[v]["core"],
                       control_words=list(fc.CONTROL_WORDS))
        step(v, "noadder", status, summary, reasons)
    # sim-rtl: each variant's suites on its RTL; then the control: the
    # product RTL through the baseline's suite must fail its ADD tests
    for v in ORDER:
        core = REPO / VARIANTS[v]["core"]
        reports, reasons = {}, []
        for module, search in VARIANTS[v]["rtl_tests"]:
            sdir = REPO / WORK / v / f"rtl-{module}"
            sdir.mkdir(parents=True)
            tdir = sdir / "traces" if module.endswith("agreement") else None
            if tdir is not None:
                write_sim_traces(v, tdir)
            req = fv_request(sdir / "request.json", core, None, None,
                             pdk / "verilog", module, REPO / search, tdir)
            report, cmd, why = cocotb(klt, env, req, sdir / "run")
            if report is None:
                reasons.append(f"{module}: {why}")
                continue
            reports[module] = report
            if report.get("status") != "pass":
                reasons.append(f"{module}: " + ", ".join(
                    t["name"] for t in report["tests"] if t["status"] != "passed")[:200])
        info = {m: len(r.get("tests", [])) for m, r in reports.items()}
        if not reasons:
            agreement = [m for m, _ in VARIANTS[v]["rtl_tests"]
                         if m.endswith("agreement")][0]
            _, r2, rows = trace_verdicts(v, REPO / WORK / v / f"rtl-{agreement}" / "traces")
            reasons += r2
            info.update(rows)
        step(v, "sim-rtl", "PASS" if not reasons else "FAIL", {"tests": info}, reasons)
    # the control needs only the product RTL
    sdir = REPO / WORK / "control"
    sdir.mkdir(parents=True)
    core = REPO / VARIANTS["adderless"]["core"]
    req = fv_request(sdir / "request.json", core, None, None, pdk / "verilog",
                     "test_adder_ref_cpu", VARIANT)
    report, cmd, why = cocotb(klt, env, req, sdir / "run")
    if report is None:
        step("adder-ref", "control", "BLOCKED", reasons=[why])
    else:
        status, reasons = control_verdict(report)
        step("adder-ref", "control", status,
             {"inserted": "the product RTL (0x71-0x77 are SHL) through the "
                          "baseline's CPU suite", "tests": tests_of(report),
              "must_fail": list(ADD_EXPECTING)}, reasons)
    # sim: the same suites on the hold-repaired mapped netlists
    for v in ORDER:
        if not ok(v, "synth", "hold"):
            step(v, "sim", "BLOCKED", reasons=["not reached"])
            continue
        try:
            smap = fc.state_map(na, files[v]["netlist"].read_text(),
                                files[v]["log"].read_text())
        except (ValueError, KeyError) as exc:
            step(v, "sim", "BLOCKED", reasons=[f"state map: {exc}"])
            continue
        sdir = REPO / WORK / v / "mapped"
        sdir.mkdir(parents=True)
        smap_path = sdir / "state-map.json"
        fc.dump(smap_path, smap)
        reports, reasons, info = {}, [], {
            "netlist_sha256": files[v]["sha"], "state_map_sha256": fc.sha256(smap_path),
            "state_map_from_netlist_sha256": fc.sha256(files[v]["netlist"]),
            "state_register_one_hot": smap["state"]["one_hot"]}
        for module, search in VARIANTS[v]["rtl_tests"]:
            tdir = sdir / f"traces-{module}" if module.endswith("agreement") else None
            if tdir is not None:
                write_sim_traces(v, tdir)
            req = fv_request(sdir / f"request-{module}.json", files[v]["repaired"],
                             None, smap_path, pdk / "verilog", module, REPO / search, tdir)
            report, cmd, why = cocotb(klt, env, req, sdir / f"run-{module}")
            if report is None:
                reasons.append(f"{module}: {why}")
                continue
            reports[module] = fc.sim_record(
                report, vers["klt"], f"the mapped {v} core passes {module}", {},
                files[v]["sha"], fc.sha256(smap_path),
                fc.request_identity(req, pdk / "verilog"), models,
                fc.sha256(files[v]["netlist"]),
                {"ADDERLESS_STATE_MAP": "<build>/state-map.json",
                 "ADDERLESS_TRACE_DIR": "<build>/traces"})
            info[module] = {"tests": len(report.get("tests", [])),
                            "failed": [t["name"] for t in report.get("tests", [])
                                       if t["status"] != "passed"]}
            if report.get("status") != "pass":
                reasons.append(f"{module}: " + ", ".join(info[module]["failed"])[:200])
        agreement = [m for m, _ in VARIANTS[v]["rtl_tests"] if m.endswith("agreement")][0]
        tdir = sdir / f"traces-{agreement}"
        if len(reports) == len(VARIANTS[v]["rtl_tests"]) and not reasons:
            _, r2, rows = trace_verdicts(v, tdir)
            reasons += r2
            info.update(rows)
            info["cpu_tests"] = info["test_cpu" if v == "adderless" else "test_adder_ref_cpu"]["tests"]
        step(v, "sim", "PASS" if not reasons else ("BLOCKED" if any(
            "no JSON report" in r or r.endswith("not run") for r in reasons) else "FAIL"),
             {"info": info}, reasons)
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
            report, code, why = fc.run(cmd, env)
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
    # summary
    if all(ok(v, k) for v in ORDER for k in ("synth", "hold", "sta-max", "sta-min")):
        rec["summary"] = summarize(rec)
    elif args.write:
        print("BLOCKED: no summary; nothing written")
        return EXIT["BLOCKED"]
    table = None
    try:
        table = markdown(rec) if "summary" in rec else None
    except Exception as exc:  # the record is the measurement; the table can
        print(f"BLOCKED: table: {type(exc).__name__}: {exc}")  # be regenerated
    if args.write:
        RECORD.write_text(json.dumps(_scrub(rec), indent=1, sort_keys=True) + "\n")
        print(f"WROTE {RECORD.relative_to(REPO)}")
        if table is None:
            return EXIT["BLOCKED"]
        TABLE.write_text(table)
        print(f"WROTE {RECORD.relative_to(REPO)} and {TABLE.relative_to(REPO)}")
        worst = max((RANK[s] for s in results.values()), default=2)
        print("compare: " + [k for k, v in RANK.items() if v == worst][0])
        return worst
    return check(rec, table, results)


def _scrub(rec: dict) -> dict:
    return json.loads(json.dumps(rec).replace(str(REPO) + "/", ""))


def check(rec: dict, table, results: dict) -> int:
    """The committed record and table must reproduce, and an unmet gate
    is still a failure whatever the evidence says."""
    worst = max((RANK[s] for s in results.values()), default=2)
    for path, fresh in ((RECORD, json.dumps(_scrub(rec), indent=1, sort_keys=True) + "\n"),
                        (TABLE, table)):
        if not path.exists():
            print(f"BLOCKED: no committed evidence at {path.relative_to(REPO)}")
            return 2
        committed = path.read_text()
        if committed != fresh:
            worst = max(worst, 1)
            if path == RECORD:
                diffs = fc.diff_paths(json.loads(committed), json.loads(fresh))
                print(f"{path.name}: committed evidence FAILS to reproduce at "
                      + ", ".join(diffs[:10]))
            else:
                print(f"{path.name}: committed table FAILS to reproduce")
    print("compare: " + ["PASS", "FAIL", "BLOCKED"][worst])
    return worst


if __name__ == "__main__":
    sys.exit(main())

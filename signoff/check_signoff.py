#!/usr/bin/env python3
"""Check that the committed signoff record still follows from the tree.

The following have to hold:

- each attestation envelope reproduces from its inventory
  (`klt signoff --attest N --check`), which names a changed file;
- the tier report reproduces from the block manifest
  (`klt signoff --manifest ... --check`), which catches a hand-edited status
  and a stale manifest pin;
- the manifest states the spec's status and rows as `spec/target-table.md`
  does;
- the cited physical records match their file digests, and their layout,
  DEF and LVS reference digests agree with the route that produced them;
- the ERC record names its supply spec, whose bytes are the ones it read;
- the netlist digests in the item-1 inventory are the ones the CPU flow
  recorded in `flow/evidence/`;
- the item-7 run matches the recorded route, extraction and directed suite;
- item 5 cites a `klt sta` report for every RC condition, load and slew and
  the agreement run, all naming the recorded route, and the applicable
  timing checks pass in every one;
- item 6 binds its statement to the target table itself;
- item 8 reports every row and binds its corner figures and limiting paths
  to the same routed build.

No PDK and no simulator: the testbench cold starts are `local_only`, so
`--check` carries their committed outcome. The pinned `klt` comes from
`$KLT`, else `.venv-fv/bin/klt`.

Exits 0 when everything holds, 1 otherwise, including when `klt` itself fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

import characterization

HERE = Path(__file__).resolve().parent.parent
# The timing rules are the flow's own; importing it needs the standard
# library only.
sys.path.insert(0, str(HERE / "flow"))
import corner_evidence as corner  # noqa: E402
import flow_cpu as cpu  # noqa: E402
import flow_physical as physical  # noqa: E402

ITEMS = (1, 8, 9, 10)
MANIFEST = "signoff/block-manifest.json"
REPORT = "signoff/tier-report.json"
ROUTED_SIM = "verification/evidence/cpu-routed.json"
SPEC = "spec/target-table.md"
CORNER_DIR = "verification/evidence/corner"
STA_RECORD = "flow/evidence/cpu-sta-extracted.json"
STATEMENT = "signoff/item6-statement.json"
# Item-1 netlist -> the flow record that holds its digest.
NETLISTS = {
    "flow/netlists/adderless_core_synth.v": "flow/evidence/cpu-synth.json",
    "flow/netlists/adderless_core_hold.v": "flow/evidence/cpu-hold.json",
}


def load(root: Path, name: str) -> dict:
    return json.loads((root / name).read_text(encoding="utf-8"))


def klt_json(klt: str, root: Path, args: list[str]) -> tuple[int, dict]:
    """Run `klt signoff ARGS`; raise RuntimeError if it gave no verdict."""
    run = subprocess.run(
        [klt, "signoff", *args, "--format", "json"],
        cwd=root, capture_output=True, text=True,
    )
    # 0 and 3 are verdicts. Anything else means nothing was checked.
    if run.returncode not in (0, 3):
        raise RuntimeError(f"klt exited {run.returncode}: {run.stderr.strip()[-2000:]}")
    return run.returncode, json.loads(run.stdout)


def attestation_problems(klt: str, root: Path, item: int) -> list[str]:
    inventory = f"signoff/item{item}-inventory.json"
    envelope = f"signoff/envelopes/item{item}.json"
    code, result = klt_json(
        klt, root,
        ["--attest", str(item), "--inventory", inventory, "--check", envelope])
    if code == 0 and result["status"] == "match":
        return []
    problems = []
    for check in result.get("fresh", {}).get("attestation", {}).get("checks", []):
        if not check["passed"]:
            what = (check.get("path") or check.get("target")
                    or check.get("name") or check.get("role"))
            problems.append(f"item {item}: check failed: {what}")
            # A recorded-digest check names the files that differ here.
            problems += [f"item {item}: differs from its record: {m['path']}"
                         for m in check.get("mismatches", [])]
    for entry in result.get("drift", []):
        what = entry.get("check", {}).get("path") or entry["field"]
        problems.append(f"item {item}: {envelope} no longer reproduces: {what}")
    return problems or [f"item {item}: {envelope}: {result['status']} (exit {code})"]


def report_problems(klt: str, root: Path) -> list[str]:
    code, result = klt_json(klt, root, ["--manifest", MANIFEST, "--check", REPORT])
    if code == 0 and result["status"] == "match":
        return []
    problems = [
        f"{REPORT}: {entry['field']}: committed {entry.get('committed')!r:.80}, "
        f"fresh {entry.get('fresh')!r:.80}"
        for entry in result.get("drift", [])
    ]
    return problems or [f"{REPORT}: {result['status']} (exit {code})"]


def spec_rows(text: str) -> tuple[str, dict]:
    """The document status and the rows of the target table."""
    status = text.split("**Status:", 1)[1].split("**", 1)[0].strip()
    rows = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 6 and cells[0].isdigit():
            rows[cells[0]] = {"parameter": cells[1], "target": cells[2]}
    if not rows:
        raise ValueError(f"{SPEC}: no table rows found")
    return status, rows


def manifest_problems(root: Path) -> list[str]:
    manifest = load(root, MANIFEST)
    declared = manifest["specification"]
    status, rows = spec_rows((root / SPEC).read_text(encoding="utf-8"))
    problems = []
    declared_rows = {i: {"parameter": row["parameter"], "status": status} for i, row in rows.items()}
    if (declared["status"], declared["rows"]) != (status, declared_rows):
        problems.append(f"{MANIFEST}: `specification` disagrees with {SPEC}")
    problems += physical_record_problems(root, manifest)
    problems += characterization_problems(root, rows)
    return problems


def characterization_problems(root: Path, spec: dict) -> list[str]:
    """Check the content of the report. klt binds its bytes and metric fields."""
    report = load(root, characterization.REPORT)
    rows = report["spec_rows"]
    problems = []
    reported_rows = {row["row"]: {k: row[k] for k in ("parameter", "target")} for row in rows}
    if report["specification"] != SPEC or len(rows) != len(spec) or reported_rows != spec:
        problems.append("item 8: characterization rows differ from the ratified table")
    for row in rows:
        if (not row["evidence"] or not row["finding"] or
                row["verdict"] not in ("met", "unmet", "not_verified") or
                (row["verdict"] != "met" and not (row.get("gap") and row.get("tracking_issue")))):
            problems.append(f"item 8: row {row['row']} lacks a verdict, evidence or owned gap")
    if load(root, characterization.INVENTORY) != characterization.inventory(report):
        problems.append("item 8: inventory differs from the report's citations or metric bindings")
    grade = next(r for r in load(root, REPORT)["items"] if r["id"] == 8)
    citation = grade["citation"] or {}
    if (grade["status"] != "met" or citation.get("file") != "signoff/envelopes/item8.json"
            or not citation.get("attestation", {}).get("tool_produced")):
        problems.append("item 8: the grader must accept the characterization attestation")
    return problems + characterization_metric_problems(root, report)


def characterization_metric_problems(root: Path, report: dict) -> list[str]:
    """Bind the corner readings to the route, measurement and limiting path."""
    problems = []
    records = report["records"]
    route = load(root, "flow/evidence/cpu-par.json")["flow"]["route_artifacts"]
    build = report["build"]
    if (build["routed_def_sha256"] != route["adderless_core.def"] or
            build["routed_netlist_sha256"] != route["adderless_core.v"]):
        problems.append("item 8: characterization identifies a different build")
    area_path = records["area_measurement"]["file"]
    area = load(root, area_path)
    if (area_path != load(root, "flow/evidence/cpu-area.json")["flow"]["measurement"]
            or area["evidence"]["par"]["flow"]["route_artifacts"] != route
            or not (area["establishes_achieved_area"] and area["drc_lvs_clean"])):
        problems.append("item 8: area must come from the current DRC-clean, LVS-matched route")

    sta = load(root, records["characterization_sta"]["file"])
    req = corner_sta_request(0.05, 1.0)
    req["constraints"]["report_ports"] = ["ack"]
    reference = load(root, f"{CORNER_DIR}/{corner.sta_name('max', 0.05, 1.0)}")
    metadata = sta["corner_evidence"]
    if (sta["provenance"]["input"]["content_hash"] != "sha256:" + route["adderless_core.def"]
            or sta["provenance"]["request_sha256"] != request_digest(req)
            or sta["provenance"]["klt_git_commit"] != reference["provenance"]["klt_git_commit"]
            or sta["engine_version"] != reference["engine_version"]
            or sta["spef_content_hash"] != "sha256:" + metadata["spef_sha256"]
            or any(metadata[k] != v for k, v in reference["corner_evidence"].items()
                   if k != "spef_sha256")):
        problems.append("item 8: STA must use the recorded DEF, max-RC extraction and budgets")

    matrix = [load(root, f"{CORNER_DIR}/{corner.sta_name(*v)}")["corners"] for v in corner.VIEWS]
    problems += characterization.view_problems(report, sta, area["core_area_mm2"],
                                              matrix, physical.CORNERS)
    return problems


def supply_spec_problems(root: Path, name: str, record: dict) -> list[str]:
    """The grader opens the ERC record's `spec` to read the supply
    declaration. Require it whether or not item 11 is met."""
    spec = record.get("spec")
    if not isinstance(spec, str) or not spec:
        return [f"{name}: names no supply spec (`spec`)"]
    path = root / spec
    if (Path(spec).is_absolute() or not path.resolve().is_relative_to(root.resolve())
            or not path.is_file()):
        return [f"{name}: supply spec {spec} is not a file in the repository"]
    digest = "sha256:" + hashlib.sha256(path.read_bytes()).hexdigest()
    if record["provenance"]["spec"]["content_hash"] != digest:
        return [f"{name}: supply spec {spec} differs from the one ERC read"]
    return []


def physical_record_problems(root: Path, manifest: dict) -> list[str]:
    pins = manifest["physical_record_sha256"]
    route = "flow/evidence/cpu-par.json"
    taps = "flow/evidence/cpu-tap-distance.json"
    control = "flow/evidence/cpu-supply-control.json"
    files = {route, taps, control, "flow/evidence/cpu-erc.json", ROUTED_SIM}
    met = {str(row["id"]) for row in load(root, REPORT)["items"] if row["status"] == "met"}
    required = set()
    if "3" in met:
        required.add(taps)
    if "11" in met:
        required.add(control)
    for item in ("2", "3", "4", "11"):
        entries = manifest["evidence"].get(item, [])
        if isinstance(entries, dict):
            entries = [entries]
        cited = {entry["file"] for entry in entries}
        files.update(cited)
        if item in met:
            required.update(cited)

    # klt checks each citation's input pin independently. Compare the
    # physical reports it actually grades to the outputs of this CPU route.
    artifacts = load(root, route)["flow"].get("route_artifacts", {})
    problems = []
    for name in sorted(files):
        data = (root / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != pins.get(name):
            problems.append(f"{name}: differs from its physical record pin in {MANIFEST}")
        record = json.loads(data)
        flow = record.get("flow", {})
        if name in required:
            if (flow or name == taps) and record.get("flow", record).get("verdict") != "PASS":
                problems.append(f"{name}: met item requires a passing flow verdict")
            if flow.get("step") == "lvs" and record["power_connectivity"]["status"] != "match":
                problems.append(f"{name}: met item requires matching supply connectivity")
        if flow.get("verdict") == "BLOCKED":
            continue  # no measured input
        if flow.get("step") in ("drc", "lvs", "erc"):
            routed_gds_hash = "sha256:" + artifacts["adderless_core.gds"]
            if record["provenance"]["input"]["content_hash"] != routed_gds_hash:
                problems.append(f"{name}: input differs from the routed GDS")
        if flow.get("step") == "erc":
            problems += supply_spec_problems(root, name, record)
        if name == taps and record["def_sha256"] != artifacts["adderless_core.def"]:
            problems.append(f"{name}: placement differs from the routed DEF")
        # The control uses a modified GDS but the same LVS reference.
        if flow.get("step") in ("lvs", "control"):
            if record["environment"]["reference_sha256"] != artifacts["adderless_core.v"]:
                problems.append(f"{name}: reference differs from the routed netlist")
    return problems


def netlist_problems(root: Path) -> list[str]:
    derived = {entry["path"]: entry["recorded"]["derived_sha256"]
               for entry in load(root, "signoff/item1-inventory.json")["derived"]}
    if set(derived) != set(NETLISTS):
        return ["signoff/item1-inventory.json: derived netlists differ from "
                "the ones check_signoff.py binds to flow records"]
    return [
        f"signoff/item1-inventory.json: {netlist} digest is not the one in {record}"
        for netlist, record in NETLISTS.items()
        if derived[netlist] != load(root, record)["netlist_sha256"]
    ]


def routed_simulation_problems(root: Path) -> list[str]:
    """A new routed build or changed bench invalidates the previous simulation."""
    entry = load(root, MANIFEST)["evidence"]["7"]
    if entry.get("file") != ROUTED_SIM or entry.get("require_sdf_delay_complete") is not True:
        return ["item 7: expected the routed simulation with complete delay annotation"]
    evidence = load(root, ROUTED_SIM)
    run = evidence["routed_simulation"]
    par = load(root, "flow/evidence/cpu-par.json")["flow"]
    files = ("adderless_core.def", "adderless_core.v")
    problems = []
    if not any(row["id"] == 7 and row["status"] == "met" for row in load(root, REPORT)["items"]):
        problems.append("item 7: the grader must accept the routed simulation")
    if par["verdict"] != "PASS" or run["route_artifacts"] != {
            f: par["route_artifacts"][f] for f in files}:
        problems.append("item 7: simulation and cpu-par.json name different routes")
    sta = load(root, "flow/evidence/cpu-sta-extracted.json")
    rc = sta["rc_conditions"][run["rc_corner"]]
    if (run["spef_content_sha256"] != rc["spef_content_sha256"] or
            run["rc_rules_sha256"] != rc["rules_sha256"] or
            run["clock_period_ns"] != sta["clock_period_ns"]):
        problems.append("item 7: extraction or clock differs from cpu-sta-extracted.json")
    sdf = evidence["environment"]["sdf"]
    if sdf["file"]["sha256"] != "sha256:" + evidence["provenance"]["sdf_sha256"]:
        problems.append("item 7: annotated SDF differs from its provenance")
    wires = sdf["interconnect_delays"]
    if not 0 < wires["non_zero"] <= wires["total"] or wires["unclassified"]:
        problems.append("item 7: missing classified, nonzero routed wire delays")
    expected = load(root, "verification/evidence/cpu-mapped.json")["tests"]
    if sorted(t["name"] for t in expected) != sorted(t["name"] for t in evidence["tests"]
                                                      if t["status"] == "passed"):
        problems.append("item 7: directed test results differ from the full mapped suite")
    # klt fingerprints the HDL sources. The Python bench and its cases are
    # imported at runtime and fingerprinted by the simulation runner.
    hdl = {s["path"]: s["sha256"] for s in evidence["environment"]["sources"]
           if s["scope"] == "repo"}
    digests = {p: hdl[p] for p in ("rtl/adderless_cpu.v", "verification/tb_cpu.v")}
    for name in ("test_cpu", "cpu_bench"):
        digests[f"verification/{name}.py"] = run[name + "_sha256"]
    for path, digest in digests.items():
        if hashlib.sha256((root / path).read_bytes()).hexdigest() != digest:
            problems.append(f"item 7: {path} differs from the routed simulation")
    return problems


def request_digest(doc: dict) -> str:
    """klt's `request_sha256`: compact JSON with sorted keys."""
    return hashlib.sha256(json.dumps(
        doc, sort_keys=True, separators=(",", ":")).encode()).hexdigest()


def corner_sta_request(load: float, slew: float) -> dict:
    """The request flow_physical.sta_request writes, at DR-0006's budgets."""
    constraints = cpu.sdc(load, slew)
    constraints["propagated_clock"] = True
    return {"schema": "klt.sta.request/1", "def": "../../../par-cpu/adderless_core.def",
            "hdl_toplevel": physical.TOP,
            "pdk": {"cell_library": physical.LIB, "corners": list(physical.CORNERS)},
            "constraints": constraints, "geometry_source": "routed",
            "spef": "../adderless_core.spef"}


def corner_sta_problems(root: Path, route: dict) -> list[str]:
    """Each RC, load and slew report times the recorded route and passes the
    checks its RC condition grades."""
    record = load(root, STA_RECORD)
    if record["flow"]["verdict"] != "PASS":
        return [f"item 5: {STA_RECORD} is not PASS"]
    problems = []
    for rc, load_pf, slew in corner.VIEWS:
        name = f"{CORNER_DIR}/{corner.sta_name(rc, load_pf, slew)}"
        report = load(root, name)
        condition = record["rc_conditions"][rc]
        views = [v for v in condition["views"]
                 if (v["load_pf"], v["input_transition_ns"]) == (load_pf, slew)]
        if len(views) != 1:
            problems.append(f"item 5: {STA_RECORD} lacks {rc} {load_pf} pF {slew} ns")
            continue
        block = report["corner_evidence"]
        expected = {"rc_condition": rc, "load_pf": load_pf, "input_transition_ns": slew,
                    "spef_content_sha256": condition["spef_content_sha256"],
                    "rc_rules_sha256": condition["rules_sha256"],
                    "spef_sha256": block["spef_sha256"]}
        if block != expected or report["spef_content_hash"] != "sha256:" + block["spef_sha256"]:
            problems.append(f"item 5: {name}: RC condition or extraction differs")
        if report["provenance"]["input"]["content_hash"] != "sha256:" + route["adderless_core.def"]:
            problems.append(f"item 5: {name}: times a different routed DEF")
        if report["provenance"]["request_sha256"] != request_digest(
                corner_sta_request(load_pf, slew)):
            problems.append(f"item 5: {name}: request differs from DR-0006's "
                            "corners, load, slew or budgets")
        for reason in cpu.sta_version_reasons(
                report, record["flow"]["engine_versions"]["openroad"]):
            problems.append(f"item 5: {name}: {reason}")
        # judge_sta applies setup or hold, OUT release and the interface paths
        # by RC condition, complete SPEF annotation, propagated clocks and the
        # first-stage IRQ as the only unconstrained endpoint.
        verdict, reasons = physical.judge_sta(
            report, views[0]["clock_slew_pass"], rc, True, record["design_endpoints"])
        if verdict != "PASS":
            problems.append(f"item 5: {name}: timing {verdict}: " + "; ".join(reasons[:3]))
        if corner.timing_values(report) != corner.timing_values(views[0]["klt_sta"]):
            problems.append(f"item 5: {name}: timing differs from {STA_RECORD}")
    return problems


def corner_fv_problems(root: Path, route: dict) -> list[str]:
    """The agreement run passes every program on the recorded netlist."""
    name = f"{CORNER_DIR}/{corner.AGREEMENT}"
    report = load(root, name)
    block = report["corner_evidence"]
    netlist = route["adderless_core.v"]
    problems = []
    if (block["netlist_sha256"] != netlist
            or report["environment"]["sources"][0]["sha256"] != netlist):
        problems.append(f"item 5: {name}: simulates a different routed netlist")
    if (block["delay_model"], block["clock_period_ns"]) != (corner.DELAY_MODEL, 100.0) \
            or report["environment"]["sdf"] is not None:
        problems.append(f"item 5: {name}: delay model or clock differs")
    if report["provenance"]["request_sha256"] != request_digest(
            load(root, f"{CORNER_DIR}/{corner.REQUEST}")):
        problems.append(f"item 5: {name}: not the committed request's run")
    expected = load(root, "flow/evidence/cpu-routed.json")["agreement_tests"]
    programs = load(root, "verification/agreement/suite.json")["programs"]
    results = {t["name"]: t["status"] for t in report["tests"]}
    missing = [p["name"] for p in programs
               if f"{cpu.AGREEMENT_MODULE}.agree_{p['name']}" not in results
               and f"agree_{p['name']}" not in results]
    if (set(results) != set(expected) or missing
            or len(report["tests"]) != len(expected)
            or set(results.values()) != {"passed"}
            or not block["trace_rows_compared"] > 0):
        problems.append(f"item 5: {name}: agreement results are missing or not passing")
    if block["bench_sha256"] != corner.bench_digests(root):
        problems.append(f"item 5: {name}: the bench, programs or traces have changed")
    for path in ("rtl/adderless_cpu.v", "verification/tb_cpu.v"):
        recorded = [s["sha256"] for s in report["environment"]["sources"]
                    if s["path"] == path]
        if recorded != [hashlib.sha256((root / path).read_bytes()).hexdigest()]:
            problems.append(f"item 5: {path} differs from the agreement run")
    return problems


def corner_problems(root: Path) -> list[str]:
    manifest = load(root, MANIFEST)
    entries = manifest["evidence"].get("5", [])
    cited = {e["file"]: e for e in (entries if isinstance(entries, list) else [entries])}
    wanted = [f"{CORNER_DIR}/{corner.sta_name(*view)}" for view in corner.VIEWS]
    wanted.append(f"{CORNER_DIR}/{corner.AGREEMENT}")
    problems = [f"item 5: {name} is not cited" for name in wanted if name not in cited]
    problems += [f"item 5: unexpected citation {name}" for name in cited if name not in wanted]
    fv = cited.get(wanted[-1], {})
    if fv and fv.get("request") != f"{CORNER_DIR}/{corner.REQUEST}":
        problems.append("item 5: the agreement citation does not name its request")
    for name in wanted[:-1]:
        opts = ("require_routed_geometry", "require_annotation_complete",
                "require_measured_hold_slack")
        if name in cited and not all(cited[name].get(o) is True for o in opts):
            problems.append(f"item 5: {name}: a grader requirement is off")
    pins = manifest["physical_record_sha256"]
    for name in [*wanted, f"{CORNER_DIR}/{corner.REQUEST}", STA_RECORD]:
        if hashlib.sha256((root / name).read_bytes()).hexdigest() != pins.get(name):
            problems.append(f"{name}: differs from its physical record pin in {MANIFEST}")
    par = load(root, "flow/evidence/cpu-par.json")["flow"]
    if par["verdict"] != "PASS":
        problems.append("item 5: the route record is not PASS")
    problems += corner_sta_problems(root, par["route_artifacts"])
    problems += corner_fv_problems(root, par["route_artifacts"])
    statuses = {row["id"]: row["status"] for row in load(root, REPORT)["items"]}
    if statuses[5] != "met":
        problems.append("item 5: the grader must accept the corner evidence")
    entry = manifest["evidence"].get("6", {}).get("not_applicable")
    if entry is not None:
        if (entry["spec"]["file"], entry["statement"]["file"]) != (SPEC, STATEMENT):
            problems.append("item 6: not bound to the target table and its statement")
        if statuses[6] != "not_applicable":
            problems.append("item 6: the grader must accept the statement")
    return problems


def check(klt: str, root: Path) -> list[str]:
    problems = []
    try:
        problems += manifest_problems(root)
        problems += netlist_problems(root)
        problems += routed_simulation_problems(root)
        problems += corner_problems(root)
        for item in ITEMS:
            problems += attestation_problems(klt, root, item)
        problems += report_problems(klt, root)
    except (OSError, ValueError, KeyError, IndexError, RuntimeError) as exc:
        problems.append(f"could not check: {type(exc).__name__}: {exc}")
    return problems


def klt_path() -> str:
    return os.path.abspath(os.environ.get("KLT") or HERE / ".venv-fv" / "bin" / "klt")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=HERE, help="tree to check")
    root = parser.parse_args().root
    klt = klt_path()
    if not Path(klt).is_file():
        print(f"FAIL: no klt at {klt}; run `make signoff-check`", file=sys.stderr)
        return 1
    problems = check(klt, root)
    for line in problems:
        print(f"FAIL: {line}", file=sys.stderr)
    print("RESULT:", "FAIL" if problems else "PASS (signoff record reproduces)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

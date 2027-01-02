"""Grader-readable corner evidence for signoff item 5 (issue #114).

`make flow-cpu-par` leaves the routed DEF, netlist, per-RC SPEF and the
`klt sta` requests under flow/build/, and records the timing inside
flow/evidence/cpu-sta-extracted.json with the report provenance removed,
so those nested envelopes do not say which DEF they timed.  This runner
re-runs the same requests and keeps the native reports, one per RC
condition, output load and input slew.  It also keeps the native report of
the DR-0005 agreement suite on the as-built netlist (zero delay, PDK
functional cell models, 100 ns clock).

Run after `make flow-cpu-par`:

    python3 flow/corner_evidence.py [--write]
    python3 flow/corner_evidence.py --characterization [--write]

The characterization run adds the ACK output path query to the max-RC,
50 fF, 1 ns request for the five-view frequency and power report (item 8).

Both modes require the build to be the recorded route and the timing to
equal the committed extracted record.  --write publishes
verification/evidence/corner/; without it the committed reports must
reproduce.  Exit 0 PASS, 1 FAIL or drift, 2 BLOCKED.
"""

from __future__ import annotations

import argparse
import copy
import json
import os
import shutil
import sys
from itertools import product
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flow_cpu as cpu  # noqa: E402
import flow_physical as physical  # noqa: E402

REPO = cpu.REPO
OUT = cpu.VEVID / "corner"
AGREEMENT = "agreement.json"
REQUEST = "agreement-request.json"
RC = ("max", "min")
VIEWS = tuple(product(RC, physical.LOADS_PF, physical.SLEWS_NS))
TOP = physical.TOP
DELAY_MODEL = "zero delay: PDK functional cell models (FUNCTIONAL), no SDF"
# The bench code and references the agreement run imports at run time, which
# klt's HDL source list does not cover.
BENCH = ("verification/test_agreement.py", "verification/cpu_bench.py",
         "verification/agreement/**/*", "sim/**/*.py", "asm/**/*.py")


def sta_name(rc: str, load: float, slew: float) -> str:
    return f"sta-{rc}-{load}-{slew}.json"


def bench_digests(root: Path = REPO) -> dict:
    files = {path for pattern in BENCH for path in root.glob(pattern)
             if path.is_file() and "__pycache__" not in path.parts and path.suffix != ".md"
             # The simulator's and assembler's own unit tests are not imported.
             and not (path.parts[-2] in ("sim", "asm") and path.name.startswith("test_"))}
    return {p.relative_to(root).as_posix(): cpu.sha256(p) for p in sorted(files)}


class Blocked(Exception):
    pass


def require(condition: bool, what: str) -> None:
    if not condition:
        raise Blocked(what)


def timing_values(report: dict) -> list:
    return [(c["corner"], c["worst_slack_ns"], c["worst_hold_slack_ns"],
             c["timing_status"]) for c in report["corners"]]


def sta_reports(klt: Path, env: dict, route: dict, *, characterization: bool = False) -> dict:
    record = physical.load_json(cpu.EVID / "cpu-sta-extracted.json")
    require(record["flow"]["verdict"] == "PASS", "extracted timing record is not PASS")
    out = {}
    # Item 8 needs the setup path behind the frequency estimate. Request the
    # limiting output in the same STA session as the frequency and power.
    views = (("max", 0.05, 1.0),) if characterization else VIEWS
    for rc, load, slew in views:
        condition = record["rc_conditions"][rc]
        view, = (v for v in condition["views"]
                 if (v["load_pf"], v["input_transition_ns"]) == (load, slew))
        work = REPO / physical.WORK / rc
        req, spef = work / f"sta-{load}-{slew}" / "request.json", work / f"{TOP}.spef"
        require(req.is_file() and spef.is_file(), "missing build: run flow-cpu-par first")
        doc = physical.load_json(req)
        require(doc["constraints"] == view["constraints"],
                f"{rc}-{load}-{slew}: request constraints differ from the record")
        require(physical.spef_digest(spef) == condition["spef_content_sha256"],
                f"{rc}: SPEF differs from the recorded extraction")
        name = sta_name(rc, load, slew)
        if characterization:
            doc["constraints"]["report_ports"] = ["ack"]
            req = req.with_name("request-characterization.json")
            physical.dump(req, doc)
            name = "sta-characterization.json"
        report, _, why = cpu.run(
            [str(klt), "sta", str(req.relative_to(REPO)), "--pdk",
             physical.PDK_VARIANT, "--format", "json"], env)
        require(report is not None, f"{rc}-{load}-{slew}: {why}")
        require(report["provenance"]["input"]["content_hash"] ==
                "sha256:" + route[f"{TOP}.def"], "klt sta timed another DEF")
        require(report["spef_content_hash"] == "sha256:" + cpu.sha256(spef),
                "klt sta read another SPEF")
        require(timing_values(report) == timing_values(view["klt_sta"]),
                f"{rc}-{load}-{slew}: timing differs from the extracted record")
        require(not cpu.sta_version_reasons(report, openroad_version()),
                f"{rc}-{load}-{slew}: klt sta ran another OpenROAD")
        report["corner_evidence"] = {
            "rc_condition": rc, "load_pf": load, "input_transition_ns": slew,
            "spef_sha256": cpu.sha256(spef),
            "spef_content_sha256": condition["spef_content_sha256"],
            "rc_rules_sha256": condition["rules_sha256"]}
        out[name] = report
    return out


def agreement_reports(klt: Path, env: dict, route: dict) -> dict:
    """The agreement suite as routed_checks.py runs it, from a request whose
    paths do not depend on where the checkout or the PDK is."""
    from agreement import traces
    from agreement.suite import Suite

    routed = REPO / cpu.BUILD_REL / "routed"
    netlist = REPO / cpu.BUILD_REL / "par-cpu" / f"{TOP}.v"
    smap = routed / "state-map.json"
    require(netlist.is_file() and smap.is_file(), "missing build: run flow-cpu-par first")
    require(cpu.sha256(netlist) == route[netlist.name], "netlist is not the recorded route's")
    models = cpu.pdk_libs(klt, env) / "verilog"
    work = REPO / cpu.BUILD_REL / "corner"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    shutil.copyfile(smap, work / "state-map.json")
    programs = Suite().programs
    tdir = work / "traces"
    for program in programs.values():
        traces.write(tdir, program.name, "sim", traces.sim_records(program))
    req = cpu.fv_request(work / REQUEST, netlist, None, models,
                         module=cpu.AGREEMENT_MODULE)
    doc = physical.load_json(req)
    for index, name in ((-2, "primitives.v"), (-1, f"{cpu.LIB}.v")):
        shutil.copyfile(models / name, work / name)
        doc["sources"][index] = name
    # klt runs cocotb in its --outdir.
    doc["env"] = {"ADDERLESS_STATE_MAP": "../state-map.json",
                  "ADDERLESS_TRACE_DIR": "../traces"}
    cpu.dump(req, doc)
    report, _, why = cpu.run(
        [str(klt), "functional-verification", str(req), "--outdir",
         str(work / "run"), "--format", "json"], env)
    require(report is not None, f"agreement suite: {why}")
    status, reasons, rows = cpu.agreement_verdict(report, tdir, False, list(programs))
    if status != "PASS":
        raise ValueError(f"agreement suite {status}: {reasons}")
    report["corner_evidence"] = {
        "netlist_sha256": route[netlist.name], "delay_model": DELAY_MODEL,
        "clock_period_ns": cpu.CLOCK_NS, "trace_rows_compared": rows,
        "state_map_sha256": cpu.sha256(smap), "bench_sha256": bench_digests()}
    return {AGREEMENT: report, REQUEST: doc}


def openroad_version() -> str:
    record = physical.load_json(cpu.EVID / "cpu-sta-extracted.json")
    return record["flow"]["engine_versions"]["openroad"]


def comparable(report: dict) -> dict:
    """Drop what differs between two runs of the same inputs: run times,
    logs, the date-bearing SPEF file hash and the PDK's installation time.
    A reinstall of the same files changes that time; the PDK's revision and
    hashes stay."""
    out = copy.deepcopy(report)
    cpu.drop(out, ["provenance", "pdk", "install", "synced"])
    out.pop("spef_content_hash", None)
    if out.get("engine") == "openroad":
        cpu.drop_sta_version(out, openroad_version())
    out.get("corner_evidence", {}).pop("spef_sha256", None)
    for name in ("results_xml", "test_log", "build_log"):
        out.get("environment", {}).pop(name, None)
    for view in out.get("corners", []):
        view.pop("engine_log", None)  # carries per-invocation ids
    for test in out.get("tests", []):
        test.pop("real_time_s", None)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--characterization", action="store_true",
                    help="reproduce the item-8 max-RC, 50 fF, 1 ns report with ACK paths")
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    args = ap.parse_args()
    env = dict(os.environ, PDK=cpu.PDK_VARIANT)
    klt = Path(args.venv).resolve() / "bin" / "klt"
    try:
        with cpu.build_lock():
            route = physical.load_json(cpu.EVID / "cpu-par.json")["flow"]["route_artifacts"]
            reports = sta_reports(klt, env, route, characterization=args.characterization)
            if not args.characterization:
                reports.update(agreement_reports(klt, env, route))
        drift = []
        for name, report in reports.items():
            if args.write:
                physical.dump(OUT / name, report)
            else:
                drift += [f"{name}{p}" for p in cpu.diff_paths(
                    comparable(physical.load_json(OUT / name)), comparable(report))]
    except (Blocked, OSError, KeyError) as exc:
        print(f"corner-evidence: BLOCKED: {exc}")
        return cpu.EXIT["BLOCKED"]
    except ValueError as exc:
        print(f"corner-evidence: FAIL: {exc}")
        return cpu.EXIT["FAIL"]
    if drift:
        print("corner-evidence: FAIL: drift at " + ", ".join(drift[:8]))
        return cpu.EXIT["FAIL"]
    print(f"corner-evidence: PASS ({len(reports)} files "
          f"{'written' if args.write else 'reproduce'})")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

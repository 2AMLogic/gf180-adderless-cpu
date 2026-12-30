"""CPU physical-flow evidence for rtl/adderless_core.v (issue #86).

Carries the hold-repaired CPU core through place-and-route, DRC,
gate-level LVS with its power/ground half, the supply ERC read, the
core-outline measurement against DR-0006 row 10 and the extracted
five-view DR-0006 timing, from the committed requests, and writes or
checks one evidence record per step.  Reuses flow/flow_smoke.py's step
contract (its `judge`, scrubbing and comparison) and flow/flow_cpu.py's
synthesis, hold repair and DR-0006 constraints, so the physical evidence
comes from the machinery the smoke flow established and times the same
netlist the netlist estimates do.

Netlist identity.  The routed netlist is the `hold` step's output:
`klt synthesize` of flow/request-synth-cpu.json, then OpenROAD's hold
repair at the five views (flow/flow_cpu.py, `hold_repair`).  Every
record names both sha256 values, and `par` fails when either differs
from flow/evidence/cpu-synth.json and cpu-hold.json: the committed
functional and timing evidence covers exactly that netlist.

Power geometry (flow/README.md, "CPU physical flow").  The CPU power
block keeps the starter's 7-track PDN straps and takes the smoke
register's DRC-clean revision (#23): no `ongrid`, no `split_cuts`, a
10 um tapcell distance.  `constraints.max_fanout` splits the 92-fanout
reset net; without it the global router's guide tree for that net comes
back disconnected and detailed routing stops with DRT-0206 at every
utilization tried.

Supply control.  `klt erc` counts *labelled* islands, so a severed net
that carries one label still grades clean; `klt lvs` with `def_net_names`
and `power_connectivity` compares the layout's VDD/VSS against the
gate-level reference and is the read that sees a missing strap.  The
control starts from matching LVS, deletes one or more VDD Metal4 stripes,
and requires LVS to identify a VDD connectivity failure.

Extracted timing uses independent OpenRCX models for minimum and maximum
interconnect delay. Maximum RC grades setup and data_oe release; minimum
RC grades hold. Each is timed at all five Liberty views and all four
load/slew combinations. Missing sign-off models block their checks; the
nominal extraction remains available for diagnosis.

Statuses and exit codes: as flow_smoke.py (PASS 0, FAIL 1, BLOCKED 2).
The place-and-route step stops at OpenROAD's 64th detailed-route
optimization iteration, which runs for hours when the route does not
converge; a run longer than PAR_TIMEOUT_S is BLOCKED with the
detailed-route trace and the attempted outline it leaves behind.
`--write` records every step as it came out, BLOCKED and FAIL included,
as flow_smoke.py does; `--blocked-issue URL` is written into BLOCKED
records as the upstream issue they wait on.
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from itertools import product
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import flow_cpu as cpu  # noqa: E402
import flow_smoke as smoke  # noqa: E402

REPO = smoke.REPO
EVID = smoke.EVID
BUILD_REL = smoke.BUILD_REL
WORK = BUILD_REL / "physical"
PAR_DIR = BUILD_REL / "par-cpu"
TOP = "adderless_core"
LIB = cpu.LIB
PDK_VARIANT = cpu.PDK_VARIANT
CORNERS = cpu.CORNERS
RTL = cpu.RTL
LOADS_PF = (0.01, 0.05)
SLEWS_NS = (0.1, 1.0)
TARGET_MM2 = {"target": 0.05, "fallback": 0.08, "stretch": 0.03}
PAR_TIMEOUT_S = 2 * 3600
EXIT = smoke.EXIT
RANK = smoke.RANK
ERC_DECK = smoke.ERC_DECK
CONTROL_MARK = "VDD Metal4 straps deleted from the routed GDS"
SHORT_IN_ROUTE = re.compile(r"order_wires|shorts to another term")
CLAIM = ("the hold-repaired adderless_core is placed and routed with its "
         "power grid on gf180mcuC, 7-track, and read by klt for DRC, "
         "gate-level LVS with power connectivity, supply ERC, the DR-0006 "
         "row-10 core outline and the five-view extracted timing")

STEPS = [
    smoke.Step("par", "flow/request-par.json", "place-and-route", (),
               ("openroad",), "gate1_pdn"),
    smoke.Step("drc", "flow/request-drc-cpu.json", "drc", ("par",), (),
               "drc_clean"),
    smoke.Step("lvs", "flow/request-lvs-cpu.json", "lvs", ("par",), (),
               "gate2_lvs"),
    smoke.Step("erc", "flow/request-erc-cpu.json", "erc", ("par",), (),
               "gate3_erc"),
    smoke.Step("control", "flow/request-lvs-cpu.json", "lvs", ("par",),
               (), "control_fails"),
    smoke.Step("area", "flow/request-par.json", "def", ("par",), (),
               "area_recorded"),
    smoke.Step("sta", "flow/request-par.json", "sta", ("par",),
               ("openroad",), "extracted_timing"),
]
BY_NAME = {s.name: s for s in STEPS}
COMMAND = {s.name: s.command for s in STEPS}
EVIDENCE = {s.name: f"cpu-{s.name}.json" for s in STEPS}
EVIDENCE["control"] = "cpu-supply-control.json"
EVIDENCE["sta"] = "cpu-sta-extracted.json"

SCRUB = {
    "def": [],
    "sta": [["def_path"], ["spef_path"], ["provenance"], ["environment"],
            ["logs"], ["sdc"], ["script_path"], ["log_path"],
            ["corners", "engine_log"], ["corners", "deck", "path"],
            ["corners", "sdf"], ["corners", "sdf_path"]],
}
# How a non-converging route was stopped (a timeout, a tool error, a run
# cut short) is not a property of the design; the plateau it reached is.
VOLATILE_EXTRA = [["flow", "stop_cause"], ["flow", "upstream_issue"],
                  ["flow", "measurement"],
                  # raw SPEF hashes carry the extraction date;
                  # spef_content_sha256 is what reproduces
                  *(["rc_conditions", c, "spef_sha256"] for c in ("min", "max", "nominal"))]


# ----------------------------------------------------------------- helpers
def sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def spef_digest(path: Path) -> str:
    """sha256 of a SPEF without its *DATE header, the one line that differs
    between two extractions of the same geometry and model."""
    return hashlib.sha256(re.sub(rb"(?m)^\*DATE\b.*\n", b"", path.read_bytes())).hexdigest()


def rtl_hashes() -> dict:
    return {rel: sha256(REPO / rel) for rel in RTL}


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                     delete=False) as out:
        try:
            json.dump(doc, out, indent=2)
            out.write("\n")
            out.close()
            os.replace(out.name, path)
        finally:
            Path(out.name).unlink(missing_ok=True)


def committed_sha(step: str):
    """The netlist sha256 a committed flow_cpu record names, or None."""
    path = EVID / f"cpu-{step}.json"
    return load_json(path).get("netlist_sha256") if path.exists() else None


def scrub(command: str, record: dict) -> dict:
    """smoke.scrub for the shared commands; the same artifact-path drop
    for this runner's own ones."""
    if command in smoke.SCRUB:
        return smoke.scrub(command, record)
    out = copy.deepcopy(record)
    for path in SCRUB[command]:
        if path[0] == "corners":
            for corner in out.get("corners") or []:
                smoke.drop(corner, path[1:])
        else:
            smoke.drop(out, path)
    return out


def comparable(command: str, record: dict) -> dict:
    out = scrub(command, record)
    for condition in (out.get("rc_conditions") or {}).values():
        for view in condition.get("views") or []:
            # klt's per-view hash names the SPEF STA read, date line included.
            # Tie it to this run's extraction before the date-sensitive
            # hashes go; one that names another file stays and shows as drift.
            sta = view.get("klt_sta") or {}
            if sta.get("spef_content_hash") == f"sha256:{condition.get('spef_sha256')}":
                sta["spef_content_hash"] = "this condition's extraction"
            openroad = (out.get("flow") or {}).get("engine_versions", {}).get("openroad")
            if openroad:
                cpu.drop_sta_version(sta, openroad)
    for path in smoke.VOLATILE + VOLATILE_EXTRA:
        smoke.drop(out, path)
    if command == "lvs":
        smoke.drop(out, ["timing"])  # klt's per-stage wall-clock seconds
    artifacts = out.get("flow", {}).get("route_artifacts")
    if artifacts is not None:
        # logs and stage metrics carry run times; the layouts reproduce
        out["flow"]["route_artifacts"] = {k: v for k, v in artifacts.items()
                                          if not k.endswith((".log", ".json"))}
    route = out.get("flow", {}).get("route")
    if route and route.get("iterations"):
        # Compare the path to the final count. The timeout can leave more
        # repetitions of that count; retain all of them in the raw record.
        samples = route["iterations"]
        while len(samples) > 1 and samples[-2][1] == samples[-1][1]:
            samples.pop()
        route.pop("iterations_observed", None)
        smoke.drop(out, ["flow", "klt_exit"])
    return out


def par_request() -> dict:
    return load_json(REPO / BY_NAME["par"].request)


def par_file(name: str) -> Path:
    return REPO / smoke.FLOW_REL / par_request()["outputs"]["dir"] / name


def gds_path() -> Path:
    return par_file(f"{TOP}.gds")


def control_gds() -> Path:
    return REPO / WORK / "control-no-vdd-straps.gds"


def engine_versions(klt: Path) -> dict:
    out = dict(smoke.engine_versions(["yosys", "openroad"]))
    out["klt"] = subprocess.run([str(klt), "--version"], capture_output=True,
                                text=True).stdout.strip()
    return out


def flow_block(step, cmd, code, versions, elapsed, extra=None) -> dict:
    return {
        "step": step.name,
        "claim": CLAIM,
        "klt_command": [Path(cmd[0]).name] + cmd[1:] if cmd else [],
        "klt_exit": code,
        "engine_versions": versions,
        "request": step.request,
        "request_sha256": sha256(REPO / step.request) if step.request else None,
        "rtl_sha256": rtl_hashes(),
        "generated_at": datetime.datetime.now(
            datetime.UTC).isoformat(timespec="seconds"),
        "elapsed_s": round(elapsed, 3),
        **(extra or {}),
    }


def record(flow: dict, verdict: str, gates: dict, report: dict,
           reasons: list) -> dict:
    out = scrub(COMMAND[flow["step"]], report) if report else {}
    out["flow"] = dict(flow, verdict=verdict, gate=BY_NAME[flow["step"]].gate,
                       gates=gates, reasons=reasons)
    return out


def blocked(flow: dict, reasons: list) -> dict:
    extra = {"upstream_issue": ISSUE} if ISSUE else {}
    return {"flow": dict(flow, verdict="BLOCKED", gates={}, reasons=reasons, **extra)}


def describe(name: str, rec: dict) -> None:
    f = rec["flow"]
    print(f"{name}: {f['verdict']} gate={f.get('gate')} "
          + json.dumps(f.get("gates"), sort_keys=True)
          + ("" if not f["reasons"] else " -- " + "; ".join(f["reasons"])))


terminate = cpu.terminate


def run_klt(cmd: list, env: dict, timeout: int):
    """-> (report | None, exit | None, why-not); as smoke.run_klt with a
    caller-given timeout."""
    try:
        proc = cpu.run_group(cmd, cwd=REPO, env=env, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, None, f"klt did not complete within {timeout}s"
    except OSError as exc:
        return None, None, f"cannot run klt: {exc}"
    stdout, stderr = proc.stdout, proc.stderr
    report = None
    for stream in (stdout, stderr):
        try:
            report = json.loads(stream)
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(report, dict):
        return None, proc.returncode, (
            f"klt exit {proc.returncode} with no JSON report: "
            f"{smoke.tail(stdout[-600:] + stderr[-600:])}")
    if "error" in report:
        err = report["error"]
        msg = err.get("message") if isinstance(err, dict) else err
        return None, proc.returncode, f"klt error: {smoke.tail(str(msg))}"
    return report, proc.returncode, ""


def klt_command(name: str, request: str, gds: Path | None = None) -> list:
    cmd = [str(KLT), COMMAND[name]]
    if COMMAND[name] == "erc":
        cmd.append(str(gds.relative_to(REPO)))
    cmd.append(request)
    if COMMAND[name] in ("place-and-route", "sta"):
        cmd += ["--pdk", PDK_VARIANT]
    if COMMAND[name] == "erc":
        cmd += ["--top", TOP, "--pdk", ERC_DECK, "--deck", ERC_DECK]
    return cmd + ["--format", "json"]


# ------------------------------------------------------------ netlist
def prepare_netlist(klt: Path, env: dict) -> dict:
    """klt synthesize + flow_cpu.hold_repair -> the netlist request-par.json
    reads, with both sha256 values; `why` is set when there is no netlist."""
    na = cpu.load_module("check_no_adder", REPO / "tools/check_no_adder.py")
    pdk = PDK_LIBS
    work = REPO / BUILD_REL / "synth-cpu"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    resp, _, why = run_klt(
        [str(klt), "synthesize", "flow/request-synth-cpu.json", "--pdk",
         PDK_VARIANT, "--format", "json"], env, smoke.KLT_TIMEOUT_S)
    netlist, log = work / f"{TOP}_synth.v", work / f"synth_{TOP}.run.log"
    if resp is None or not log.exists() or not netlist.exists():
        return {"netlist": None, "why": why or "synthesis artifacts missing"}
    hr = cpu.hold_repair(na, netlist, pdk, REPO / BUILD_REL / "cpu" / "hold")
    if hr["netlist"] is None:
        return {"netlist": None, "synth_sha": hr["synth_sha"],
                "why": "hold repair: " + "; ".join(hr["reasons"])}
    return {"netlist": hr["netlist"], "sha": hr["sha"],
            "synth_sha": hr["synth_sha"], "cells_added": hr["cells_added"],
            "why": ""}


def pdk_libs(klt: Path, env: dict) -> Path:
    """The PDK's standard-cell directory; ValueError with klt's diagnostic."""
    proc = subprocess.run(
        [str(klt), "pdk", "find", "--format", "json", "--pdk", PDK_VARIANT],
        capture_output=True, text=True, env=env)
    try:
        if proc.returncode:
            raise ValueError
        return Path(json.loads(proc.stdout)["root"]) / PDK_VARIANT / "libs.ref" / LIB
    except (ValueError, KeyError, TypeError):
        raise ValueError(f"klt pdk find exit {proc.returncode}: "
                         f"{smoke.tail((proc.stderr or proc.stdout)[-600:])}") from None


def identity_reasons(net: dict) -> list:
    """The committed cpu-synth/cpu-hold records must name this netlist."""
    out = []
    for step, key in (("synth", "synth_sha"), ("hold", "sha")):
        want, got = committed_sha(step), net.get(key)
        if want is None:
            out.append(f"no committed flow/evidence/cpu-{step}.json")
        elif want != got:
            out.append(f"{step} netlist {got} is not the one committed "
                       f"cpu-{step}.json names ({want})")
    return out


# ------------------------------------------------------------ judges
def judge_par(report: dict, net: dict) -> tuple:
    """Gate 1 as the smoke flow reads it, plus: the route must be complete
    (no unrouted net, no routing DRC violation) and the netlist must be the
    committed hold repair."""
    verdict, gates, reasons = smoke.judge(BY_NAME["par"], report)
    cong = report.get("congestion") or {}
    completeness = cong.get("completeness") or {}
    identity = identity_reasons(net)
    if smoke.get(report, "provenance", "input", "content_hash") != "sha256:" + net["sha"]:
        identity.append("P&R report names a different input from the repaired netlist")
    gates["route_drc_violations"] = report.get("route_drc_violation_count")
    gates["unrouted_nets"] = completeness.get("unrouted_net_count")
    gates["netlist_is_committed_hold_repair"] = not identity
    if report.get("route_drc_violation_count") != 0:
        reasons.append(f"{report.get('route_drc_violation_count')} routing "
                       "DRC violations remain")
    if completeness.get("unrouted_net_count") != 0:
        reasons.append(f"{completeness.get('unrouted_net_count')} nets "
                       "with no routed wire")
    reasons += identity
    return ("BLOCKED" if verdict == "BLOCKED" else
            "PASS" if not reasons else "FAIL"), gates, reasons


def judge_control(report: dict, deleted: dict, baseline: str) -> tuple:
    """The severed layout must fail the supply gate: the LVS power/ground
    verdict is `mismatch`.  A layout klt could not read is BLOCKED."""
    pc = report.get("power_connectivity") or {}
    gates = {"baseline_lvs": baseline, "status": report.get("status"),
             "power_connectivity": pc.get("status")}
    if not deleted["deleted_vdd_straps"]:
        return "FAIL", gates, ["control removed no VDD Metal4 stripe"]
    if gates["power_connectivity"] == "mismatch":
        rules = {"power.inconsistent_pin_net", "power.unexpected_pin_net", "power.unconnected_pin"}
        gates["vdd_errors"] = sorted({f["rule"] for f in pc.get("findings", [])
                                      if f.get("pin") == "VDD" and f.get("severity") == "error"
                                      and f.get("rule") in rules})
        if gates["vdd_errors"]:
            return "PASS", gates, []
        return "FAIL", gates, ["control mismatch did not identify a VDD connectivity error"]
    if gates["power_connectivity"] == "match":
        return "FAIL", gates, [f"control did not fail: power_connectivity "
                               f"'match' with {CONTROL_MARK}"]
    return "BLOCKED", gates, [f"control LVS reached no verdict (status "
                              f"{gates['status']!r}, power_connectivity "
                              f"{gates['power_connectivity']!r})"]


def core_outline(path: Path, techlef: Path) -> dict:
    """DIEAREA and the union of the placement rows (the placement core),
    in um, from the routed DEF.  A row is nx sites wide starting at (x, y)
    and one site high; the site's size is read from the tech LEF, since
    OpenROAD writes no SITE section."""
    text = path.read_text(encoding="utf-8", errors="replace")
    dbu = re.search(r"UNITS DISTANCE MICRONS (\d+)", text)
    unit = 1.0 / int(dbu[1]) if dbu else 0.001
    m = re.search(r"DIEAREA \( (-?\d+) (-?\d+) \) \( (-?\d+) (-?\d+) \)", text)
    if not m:
        raise ValueError("no DIEAREA in the routed DEF")
    die = [int(v) * unit for v in m.groups()]
    rows = re.findall(
        r"^ROW \S+ (\S+) (-?\d+) (-?\d+) \S+ DO (\d+) BY (\d+) STEP (-?\d+)",
        text, re.M)
    if not rows:
        raise ValueError("no placement rows in the routed DEF")
    lef = techlef.read_text(encoding="utf-8", errors="replace")
    heights = {}
    for site in {r[0] for r in rows}:
        block = re.search(r"SITE " + re.escape(site) + r"\b(.*?)END " + re.escape(site),
                          lef, re.S)
        size = re.search(r"SIZE ([\d.]+) BY ([\d.]+)", block[1]) if block else None
        if not size:
            raise ValueError(f"site {site} size not in {techlef.name}")
        heights[site] = float(size[2])
    left = min(int(r[1]) for r in rows) * unit
    right = max((int(r[1]) + int(r[3]) * int(r[5])) for r in rows) * unit
    bottom = min(int(r[2]) for r in rows) * unit
    top = max((int(r[2]) * unit + heights[r[0]] * int(r[4])) for r in rows)
    die_w, die_h = die[2] - die[0], die[3] - die[1]
    return {"die_um": [round(v, 3) for v in die],
            "core_um": [round(v, 3) for v in (left, bottom, right, top)],
            "die_width_um": round(die_w, 3), "die_height_um": round(die_h, 3),
            "core_width_um": round(right - left, 3),
            "core_height_um": round(top - bottom, 3),
            "row_count": len(rows), "site_height_um": heights}


AREA_TOLERANCE_UM2 = 0.1


def area_verdict(par: dict, outline: dict, par_verdict: str, drc: str, lvs: str) -> tuple:
    """DR-0006 row 10: the placement core outline against the target, the
    fallback and the stretch.  Only a DRC-clean, LVS-matched layout
    establishes an achieved area; otherwise the outline is the attempted
    one and that is a failure."""
    mm2 = outline["core_width_um"] * outline["core_height_um"] / 1e6
    clean = par_verdict == drc == lvs == "PASS"
    reading = par.get("core_area_um2")
    # klt reports um2 to one decimal; both readings must also fall on the
    # same side of every row-10 threshold
    agrees = (cpu.number(reading)
              and abs(reading - mm2 * 1e6) <= AREA_TOLERANCE_UM2
              and all((reading / 1e6 <= limit) == (mm2 <= limit)
                      for limit in TARGET_MM2.values()))
    unconfirmed, clean = clean and not agrees, clean and agrees
    gates = {"core_area_mm2": round(mm2, 6),
             "klt_core_area_um2": par.get("core_area_um2"),
             "klt_die_area_um2": par.get("die_area_um2"),
             "within_target": mm2 <= TARGET_MM2["target"],
             "within_fallback": mm2 <= TARGET_MM2["fallback"],
             "within_stretch": mm2 <= TARGET_MM2["stretch"],
             "establishes_achieved_area": clean}
    reasons = []
    if unconfirmed:
        reasons.append(f"no achieved area: klt core_area_um2 {reading!r} does not "
                       f"confirm the DEF outline {mm2 * 1e6:.1f} um2")
    elif not clean:
        route_reason = f"par {par_verdict}, " if par_verdict == "FAIL" else ""
        reasons.append(f"attempted outline only: {route_reason}drc {drc}, "
                       f"lvs {lvs}; no achieved area")
    if not gates["within_target"]:
        reasons.append(f"row 10 target missed: {mm2:.6f} mm² > "
                       f"{TARGET_MM2['target']} mm² (within fallback: "
                       f"{gates['within_fallback']})")
    return ("PASS" if not reasons else "FAIL"), gates, reasons


def measurement_doc(area: dict) -> dict:
    """measurements/ record for one run: the row-10 outline, its boundary
    and what it was measured on."""
    g = area["flow"]["gates"]
    return {"schema": "gf180-adderless-cpu/measurements.core-area/1",
            "recorded_at": area["flow"]["generated_at"][:10],
            "row": "spec/target-table.md row 10 (DR-0006 area)",
            "boundary": ("the CPU placement core outline (width x height, the "
                         "placement rows of klt's DEF for the core): CPU "
                         "cells, control, CTS and timing repairs, "
                         "physical-only cells and the whitespace inside it; "
                         "pads and the integrator's program ROM excluded; "
                         "the fetch interface and its CPU-side logic included"),
            "targets_mm2": TARGET_MM2,
            "core_width_um": area["core_width_um"],
            "core_height_um": area["core_height_um"],
            "core_area_mm2": g["core_area_mm2"],
            "klt_core_area_um2": g["klt_core_area_um2"],
            "source": area.get("source"),
            "routed": area.get("routed"),
            "requested_utilization_pct": area.get("requested_utilization_pct"),
            "instance_count": area.get("instance_count"),
            "within_target": g["within_target"],
            "within_fallback": g["within_fallback"],
            "within_stretch": g["within_stretch"],
            "establishes_achieved_area": g["establishes_achieved_area"],
            "verdict": area["flow"]["verdict"],
            "reasons": area["flow"]["reasons"],
            "drc_lvs_clean": g["establishes_achieved_area"],
            "netlist_sha256": area["flow"].get("netlist_sha256"),
            "request": "flow/request-par.json",
            "utilization_pct": area.get("utilization_pct"),
            "evidence": {n: f"flow/evidence/{EVIDENCE[n]}"
                         for n in ("par", "drc", "lvs", "erc")},
            "engine_versions": area["flow"]["engine_versions"]}


# ------------------------------------------------------------ control
STRAP_WIDTH_UM, STRAP_MIN_HEIGHT_UM = (4.0, 5.0), 100.0


def strip_vdd_straps(src: Path, dst: Path) -> dict:
    """Delete the VDD Metal4 straps, the vertical straps that join the VDD
    rows, from the routed GDS.  A strap is a Metal4 shape 4.48 um wide
    running the core height; signal routes on Metal4 are narrower than
    4 um.  VDD and VSS straps alternate along x: the VDD set is the one
    whose straps carry the VDD pin's via4 landing, read from the DEF's
    SPECIALNETS.  -> what was deleted."""
    import pya  # klayout, a dependency of the pinned klt

    vdd_x = vdd_strap_x(par_file(f"{TOP}.def"))
    layout = pya.Layout()
    layout.read(str(src))
    top = layout.top_cell()
    metal4 = layout.layer(pya.LayerInfo(46, 0))
    deleted, kept = [], 0
    shapes = top.shapes(metal4)
    for shape in list(shapes.each()):
        box = shape.bbox()
        w, h = box.width() * layout.dbu, box.height() * layout.dbu
        if STRAP_WIDTH_UM[0] < w < STRAP_WIDTH_UM[1] and h > STRAP_MIN_HEIGHT_UM:
            cx = (box.left + box.right) / 2 * layout.dbu
            if any(abs(cx - x) < 0.01 for x in vdd_x):
                deleted.append([round(v * layout.dbu, 3) for v in
                                (box.left, box.bottom, box.right, box.top)])
                shapes.erase(shape)
            else:
                kept += 1
    options = pya.SaveLayoutOptions()
    options.gds2_write_timestamps = False  # as klt writes the routed GDS
    layout.write(str(dst), options)
    return {"deleted_vdd_straps": len(deleted), "kept_vss_straps": kept,
            "deleted_boxes_um": deleted[:6]}


def vdd_strap_x(def_path: Path) -> list:
    """x centers (um) of the Metal4 stripes the DEF's VDD SPECIALNET routes
    through: vertical STRIPE wires, 4.48 um wide."""
    text = def_path.read_text(encoding="utf-8", errors="replace")
    unit = 1.0 / int(re.search(r"UNITS DISTANCE MICRONS (\d+)", text)[1])
    special = text[text.index("SPECIALNETS"):text.index("END SPECIALNETS")] \
        if "SPECIALNETS" in text else ""
    block = re.search(r"\n\s*- VDD\b(.*?)(?=\n\s*- |\Z)", special, re.S)
    if not block:
        raise ValueError("no VDD SPECIALNET in the routed DEF")
    xs = []
    for r in re.finditer(
            r"(?:NEW|RECT) Metal4 (?:\d+ )?(?:\+ SHAPE STRIPE )?"
            r"\( (-?\d+) (-?\d+) \) \( (-?\d+) (-?\d+) \)", block.group(1)):
        x0, _, x1, _ = (int(v) * unit for v in r.groups())
        if abs(x0 - x1) < 1e-6 or 4.0 < x1 - x0 < 5.0:
            xs.append(round((x0 + x1) / 2, 3))
    if not xs:
        raise ValueError("VDD SPECIALNET carries no Metal4 stripe")
    return sorted(set(xs))


# ------------------------------------------------------------ timing
def extraction_script(path: Path, techlef: Path, rules: Path | None) -> list:
    libs = PDK_LIBS
    return [f"read_liberty {libs / 'lib' / (LIB + '__tt_025C_5v00.lib')}",
            f"read_lef {techlef}",
            f"read_lef {libs / 'lef' / (LIB + '.lef')}",
            f"read_def {par_file(TOP + '.def')}",
            "define_process_corner -ext_model_index 0 rc",
            ("extract_parasitics" if rules is None else
             f"extract_parasitics -ext_model_file {rules}"),
            f"write_spef {path}"]


def sta_request(path: Path, spef, load_pf: float, slew_ns: float) -> Path:
    """klt sta over the routed DEF with the extracted SPEF when there is
    one, propagated clocks and the DR-0006 budgets (flow_cpu.sdc) at all
    five views."""
    rel = lambda p: os.path.relpath(p, path.parent)
    cons = cpu.sdc(load_pf, slew_ns)
    cons["propagated_clock"] = True
    doc = {"schema": "klt.sta.request/1", "def": rel(par_file(TOP + ".def")),
           "hdl_toplevel": TOP,
           "pdk": {"cell_library": LIB, "corners": list(CORNERS)},
           "constraints": cons, "geometry_source": "routed"}
    if spef is not None:
        doc["spef"] = rel(spef)
    dump(path, doc)
    return path


def routed_script(corner: str, spef, load_pf: float, slew_ns: float, techlef: Path) -> list:
    """flow_cpu.timing_script's constraints over the routed DEF (with the
    extracted SPEF when there is one), a propagated clock and the
    requested slew at every input port, the clock's included."""
    cons = cpu.sdc(load_pf, slew_ns)
    return [
        f"# view {corner}",
        f"read_liberty {PDK_LIBS / 'lib' / (LIB + '__' + corner + '.lib')}",
        f"read_lef {techlef}",
        f"read_lef {PDK_LIBS / 'lef' / (LIB + '.lef')}",
        f"read_def {par_file(TOP + '.def')}",
        *([f"read_spef {spef}"] if spef is not None else []),
        "set_cmd_units -time ns -capacitance pF",
        f"create_clock -name clk -period {cpu.CLOCK_NS} [get_ports clk]",
        "set_propagated_clock [get_clocks clk]",
        f"set_clock_uncertainty -setup {cons['clock_uncertainty_ns']} [get_clocks clk]",
        f"set_clock_uncertainty -hold {cons['clock_uncertainty_ns']} [get_clocks clk]",
        *[f"set_input_delay -{b} {d[b + '_ns']} -clock clk [get_ports {{{p}}}]"
          for p, d in cons["input_delays"].items() for b in ("min", "max")],
        *[f"set_output_delay -{b} {d[b + '_ns']} -clock clk [get_ports {{{p}}}]"
          for p, d in cons["output_delays"].items() for b in ("min", "max")],
        # includes clk: a propagated clock takes its slew from the port,
        # not from set_clock_transition
        f"set_input_transition {cons['input_transition_ns']} [all_inputs]",
        f"set_load {cons['output_load_pf']} [all_outputs]",
        "set_false_path -from [get_ports irq]"]


BUFFER_CELL = re.compile(r"__(?:clk)?(?:buf|inv)_\d+$|__dly[a-d]_\d+$")
FLOP_CELL = re.compile(r"__s?dff")
RELEASE_BUDGET_NS = cpu.OUT_RELEASE_NS - cpu.sdc(LOADS_PF[0], SLEWS_NS[0])["clock_uncertainty_ns"]


def only_flop_behind(mod, start: tuple) -> str:
    """The one flip-flop whose D a net reaches, through buffers only.  Any
    other load, or a second flip-flop, is a ValueError."""
    alias = {}

    def find(bit):
        while bit in alias:
            bit = alias[bit]
        return bit

    for lhs, rhs in mod.assigns:
        for left, right in zip(lhs, rhs):
            if find(left) != find(right):
                alias[find(left)] = find(right)
    loads = {}
    for cell, inst, pins in mod.instances:
        for pin, bits in pins.items():
            if pin not in ("Z", "ZN", "Q"):
                for bit in bits:
                    loads.setdefault(find(bit), []).append((cell, inst, pin, pins))
    todo, seen, flops = [find(start)], set(), set()
    while todo:
        net = todo.pop()
        if net in seen:
            continue
        seen.add(net)
        for cell, inst, pin, pins in loads.get(net, []):
            if BUFFER_CELL.search(cell):
                todo += [find(b) for out in ("Z", "ZN") for b in pins.get(out, [])]
            elif FLOP_CELL.search(cell) and pin == "D":
                flops.add(inst)
            elif not cell.endswith("__antenna"):
                raise ValueError(f"{start[0]} also reaches {inst}/{pin} ({cell})")
    if len(flops) != 1:
        raise ValueError(f"{start[0]} reaches {len(flops)} flip-flops, not one")
    return flops.pop()


def design_endpoints(net: dict) -> dict:
    """The routed design's IRQ synchronizer (first stage: the flip-flop the
    irq port drives; second: the one that stage drives) and the vector
    capture pins, target[0..7], from the committed register map of this
    netlist.  P&R keeps instance names.  ValueError when not identified."""
    na = cpu.load_module("check_no_adder", REPO / "tools/check_no_adder.py")
    try:
        mod = na.Parser(par_file(f"{TOP}.v").read_text()).modules()[TOP]
    except na.CheckError as exc:
        raise ValueError(str(exc)) from None
    flops = {inst: pins for cell, inst, pins in mod.instances if FLOP_CELL.search(cell)}
    first = only_flop_behind(mod, ("irq", None))
    q = flops[first].get("Q")
    if not q:
        raise ValueError(f"first synchronizer stage {first} drives nothing")
    second = only_flop_behind(mod, q[0])
    cones = load_json(EVID / "cpu-noadder.json")
    if cones.get("netlist_sha256") != net["sha"]:
        raise ValueError("committed cpu-noadder.json maps another netlist's registers")
    pins = {c["register"]: c["output"] for c in cones["cones"]
            if c.get("register") and c["output"].endswith(".D")}
    vector = []
    for bit in range(8):
        inst = pins.get(f"target[{bit}]", "")[:-2]
        if inst not in flops:
            raise ValueError(f"no routed flip-flop for vector bit target[{bit}]")
        vector.append(f"{inst}/D")
    return {"irq_first_stage": f"{first}/D", "irq_second_stage": f"{second}/D",
            "vector_capture": vector}


def required_paths(ends: dict) -> dict:
    """name -> (report_checks selection, accepted endpoints), for the paths
    DR-0006 names beyond the aggregate worst ones."""
    first = ends["irq_first_stage"].rsplit("/", 1)[0]
    second, vector = ends["irq_second_stage"], ends["vector_capture"]
    return {
        "ack_output": ("-to [get_ports ack]", ["ack"]),
        "vector_capture": ("-from [get_ports {data_i[*]}] -to [get_pins {"
                           + " ".join(vector) + "}]", vector),
        "irq_second_stage": (f"-from [get_pins {{{first}/CLK}}] -to [get_pins {{{second}}}]",
                             [second])}


def only_first_stage_excepted(comp: dict, ends: dict | None) -> bool:
    """DR-0006 excepts the first synchronizer stage, and nothing else."""
    open_ends = comp.get("unconstrained_endpoints") or {}
    others = [v for k, v in comp.items()
              if isinstance(v, dict) and k != "unconstrained_endpoints"]
    return bool(ends and comp.get("status") == "incomplete"
                and open_ends.get("status") == "ok" and open_ends.get("count") == 1
                and open_ends.get("truncated") is False
                and open_ends.get("sample") == [ends["irq_first_stage"]]
                and all(v.get("status") == "ok" and v.get("count") == 0 for v in others))


def routed_views(spef: Path | None, work: Path, load: float, slew: float, techlef: Path,
                 ends: dict | None) -> dict:
    """Measure setup, hold, falling data_oe release and the required
    interface paths at this load and slew."""
    out = {}
    for corner in CORNERS:
        sdir = work / f"view-{corner}-{load}-{slew}"
        sdir.mkdir(parents=True, exist_ok=True)
        script = sdir / "view.tcl"
        lines = routed_script(corner, spef, load, slew, techlef)
        paths = {mode: sdir / f"{mode}.json" for mode in ("max", "min")}
        release = sdir / "release.json"
        lines += [f"report_checks -path_delay {mode} -format json > {path}"
                  for mode, path in paths.items()]
        lines += [
            f"set_output_delay -max -fall {cpu.CLOCK_NS - cpu.OUT_RELEASE_NS} "
            "-clock clk [get_ports data_oe]",
            "report_checks -path_delay max -fall_to [get_ports data_oe] "
            f"-format json > {release}"]
        wanted = {}
        for name, (select, endpoints) in (required_paths(ends) if ends else {}).items():
            for mode in ("max", "min"):
                wanted[f"{name}_{mode}"] = (sdir / f"{name}_{mode}.json", mode, endpoints)
                lines.append(f"report_checks -path_delay {mode} {select} "
                             f"-format json > {wanted[f'{name}_{mode}'][0]}")
        script.write_text("\n".join(lines) + "\n", encoding="utf-8")
        for path in (release, *paths.values(), *(w[0] for w in wanted.values())):
            path.unlink(missing_ok=True)
        error = cpu.run_openroad(script)
        if error:
            out[corner] = {"status": "error", "error": error}
            continue
        view = {"status": "ok"}
        for mode, path in paths.items():
            try:
                view[mode] = cpu.worst_check(path, mode)
            except (OSError, ValueError, KeyError, TypeError) as exc:
                view[mode] = {"status": "error", "error": str(exc)}
        for key, (path, mode, endpoints) in wanted.items():
            try:
                view[key] = cpu.worst_check(path, mode)
                if view[key]["endpoint"] not in endpoints:
                    raise ValueError(f"unexpected endpoint {view[key]['endpoint']}")
            except (OSError, ValueError, KeyError, TypeError) as exc:
                view[key] = {"status": "error", "error": str(exc)}
        try:
            check, = json.loads(release.read_text())["checks"]
            if check["path_type"] != "max" or check["endpoint"] != "data_oe" \
                    or not all(cpu.number(check[f]) for f in
                               ("data_arrival_time", "required_time", "slack")):
                raise ValueError("missing or invalid data_oe release timing")
            if abs(check["required_time"] * 1e9 - RELEASE_BUDGET_NS) > 1e-6:
                raise ValueError(f"data_oe release budget is {check['required_time'] * 1e9:.6f} "
                                 f"ns, not {RELEASE_BUDGET_NS} ns")
            view["data_oe_release"] = {
                "status": "ok", "startpoint": check["startpoint"],
                "arrival_ns": round(check["data_arrival_time"] * 1e9, 6),
                "required_ns": round(check["required_time"] * 1e9, 6),
                "slack_ns": round(check["slack"] * 1e9, 9)}
        except (OSError, ValueError, KeyError, TypeError) as exc:
            view["data_oe_release"] = {"status": "error", "error": str(exc)}
        out[corner] = view
    return out


def judge_sta(report: dict, views: dict, condition: str, extracted: bool,
              ends: dict | None) -> tuple:
    """Grade applicable checks at each corner. Missing coverage blocks the view."""
    missing, misses = [], []
    if report.get("status") != "ok":
        missing.append(f"status {report.get('status')!r}")
    if report.get("clock_mode") != "propagated":
        missing.append(f"clock_mode {report.get('clock_mode')!r}")
    if report.get("geometry_source") != "routed":
        missing.append("missing routed geometry")
    corners = report.get("corners") or []
    if sorted(c.get("corner") for c in corners) != sorted(CORNERS):
        missing.append(f"views returned {[c.get('corner') for c in corners]}")
    for c in corners:
        corner = c.get("corner")
        clock = c.get("clock_propagation") or {}
        sinks, latency = clock.get("clock_sinks"), clock.get("max_network_latency_ns")
        if not (cpu.number(sinks) and sinks > 0 and cpu.number(latency)):
            missing.append(f"{corner}: clock propagation not observed (clock_sinks "
                           f"{sinks}, max_network_latency_ns {latency})")
        ann = c.get("spef_annotation") or {}
        if extracted and ann.get("annotation_complete") is not True:
            missing.append(f"{corner}: SPEF annotation incomplete "
                           f"({ann.get('design_nets_annotated')}/"
                           f"{ann.get('design_nets_total')} design nets)")
        comp = c.get("constraint_completeness") or {}
        if comp.get("status") != "complete" and not only_first_stage_excepted(comp, ends):
            sample = json.dumps((comp.get("unconstrained_endpoints") or {}).get("sample"))
            missing.append(f"{corner}: constraint completeness "
                           f"{comp.get('status')}: {sample}")
        for mode, key in (("max", "worst_setup_path"), ("min", "worst_hold_path")):
            if condition not in (mode, "nominal"):
                continue
            path = c.get(key) or {}
            value = path.get("slack_ns")
            if path.get("status") != "ok" or not cpu.number(value):
                missing.append(f"{corner}: no {key} measurement ({path.get('status')})")
            elif value < 0:
                misses.append(f"{corner}: {key} {path.get('startpoint')} -> "
                              f"{path.get('endpoint')} slack {value:.3f} ns")
        view = views.get(corner) or {}
        if view.get("status") == "error":
            missing.append(f"{corner}: clock-slew pass: {view.get('error')}")
        wanted = [("max", "setup", "max"), ("min", "hold", "min"),
                  ("data_oe_release", "data_oe release", "max")]
        wanted += [(f"{n}_{m}", f"{n} {m}", m) for m in ("max", "min")
                   for n in ("ack_output", "vector_capture", "irq_second_stage")]
        for key, name, applicable in wanted:
            if condition not in (applicable, "nominal"):
                continue
            path = view.get(key) or {}
            value = path.get("slack_ns")
            if path.get("status") != "ok" or not cpu.number(value):
                missing.append(f"{corner}: no clock-slew {name} reading"
                               + (f": {path['error']}" if path.get("error") else ""))
            elif key == "data_oe_release" and not (
                    cpu.number(path.get("arrival_ns")) and path["arrival_ns"] <= RELEASE_BUDGET_NS):
                misses.append(f"{corner}: data_oe released {path.get('arrival_ns')} ns after "
                              f"the edge, budget {RELEASE_BUDGET_NS} ns")
            elif value < 0:
                misses.append(f"{corner}: clock-slew {name} "
                              f"{path.get('startpoint')} -> {path.get('endpoint', 'data_oe')} "
                              f"slack {value:.3f} ns")
    return ("BLOCKED" if missing else "FAIL" if misses else "PASS"), missing + misses


def time_condition(condition: str, env: dict, ends: dict | None,
                   openroad: str) -> dict:
    """Extract once for this RC condition and use its SPEF at every Liberty view."""
    result = {"checks": {"min": ["hold"], "max": ["setup", "data_oe_release"],
                         "nominal": ["diagnostic"]}[condition],
              "views": [], "reasons": [], "verdict": "BLOCKED"}
    work = REPO / WORK / condition
    work.mkdir()
    # open_pdks libs.tech/librelane/config.tcl pairs these process models
    # (model index zero) with the selected standard-cell library's tech LEF.
    suffix = "nom" if condition == "nominal" else condition
    techlef = PDK_LIBS / "techlef" / f"{LIB}__{suffix}.tlef"
    rules = PDK_LIBS.parents[1] / "libs.tech/librelane" / f"rules.openrcx.{PDK_VARIANT}.{suffix}"
    if not techlef.is_file():
        result["reasons"].append(f"missing {techlef.name}")
        return result
    result.update(tech_lef=techlef.name, tech_lef_sha256=sha256(techlef))
    if rules.is_file():
        result.update(rules=rules.name, rules_sha256=sha256(rules), model_index=0)
    elif condition == "nominal":
        rules = None  # nominal tech-LEF diagnostic on installations lacking RCX models
    else:
        result["reasons"].append(f"missing {condition} OpenRCX rules ({rules.name})")
        return result
    spef = work / f"{TOP}.spef"
    script = work / "extract.tcl"
    script.write_text("\n".join(extraction_script(spef, techlef, rules)) + "\n", encoding="utf-8")
    error = cpu.run_openroad(script)
    if error or not spef.is_file() or spef.stat().st_size == 0:
        result["reasons"].append(error or "extraction produced no SPEF")
        if not SHORT_IN_ROUTE.search(error):
            return result
        # Preserve diagnostic estimates, without crediting the missing extraction.
        result["reasons"].append("no extracted parasitics: routed DEF contains shorts")
        spef = None
    result.update(spef_sha256=sha256(spef) if spef else None,
                  spef_content_sha256=spef_digest(spef) if spef else None,
                  parasitics="extracted" if spef else "estimate_only")
    verdict = "PASS" if spef else "FAIL"
    for load, slew in product(LOADS_PF, SLEWS_NS):
        directory = work / f"sta-{load}-{slew}"
        req = sta_request(directory / "request.json", spef, load, slew)
        report, _, why = run_klt(klt_command("sta", str(req.relative_to(REPO))),
                                 env, smoke.KLT_TIMEOUT_S)
        view = {"load_pf": load, "input_transition_ns": slew,
                "constraints": load_json(req)["constraints"]}
        result["views"].append(view)
        if report is None:
            view.update(verdict="BLOCKED", reasons=[why])
            result["reasons"].append(f"{load}-{slew}: {why}")
            return result
        views = routed_views(spef, directory, load, slew, techlef, ends)
        status, reasons = judge_sta(report, views, condition, spef is not None, ends)
        if spef and report.get("spef_content_hash") != f"sha256:{result['spef_sha256']}":
            status = "BLOCKED"
            reasons.append("klt sta does not identify this condition's SPEF "
                           f"(spef_content_hash {report.get('spef_content_hash')})")
        foreign = cpu.sta_version_reasons(report, openroad)
        if foreign:
            status = "BLOCKED"
            reasons += foreign
        view.update(klt_sta=scrub("sta", report), clock_slew_pass=views, verdict=status)
        result["reasons"].extend(f"{load}-{slew}: {r}" for r in reasons)
        verdict = cpu.worse(verdict, status)
    result["verdict"] = verdict
    return result


def extracted_timing(flow: dict, env: dict, par_verdict: str, net: dict) -> dict:
    try:
        ends, unidentified = design_endpoints(net), None
    except (OSError, ValueError, KeyError, TypeError) as exc:
        ends, unidentified = None, f"synchronizer and interface paths not identified: {exc}"
    conditions = {name: time_condition(name, env, ends, flow["engine_versions"]["openroad"])
                  for name in ("min", "max")}
    if (conditions["min"].get("rules_sha256") and
            conditions["min"]["rules_sha256"] == conditions["max"].get("rules_sha256")):
        for result in conditions.values():
            result["verdict"] = "BLOCKED"
            result["reasons"].append("the min and max RC rules are identical")
    reasons = [f"{kind}: {why}" for kind, result in conditions.items()
               for why in result["reasons"]]
    if unidentified:
        reasons.insert(0, unidentified)
    verdict = cpu.worse(conditions["min"]["verdict"], conditions["max"]["verdict"])
    if verdict == "BLOCKED":
        # Retain the nominal observation separately from the sign-off verdict.
        conditions["nominal"] = time_condition("nominal", env, ends,
                                      flow["engine_versions"]["openroad"])
    gates = {k: r["verdict"] for k, r in conditions.items()}
    # A route that is incomplete, or not of the committed netlist, is still
    # timed for diagnosis but can never pass.
    gates["eligible_route"] = par_verdict == "PASS"
    if not gates["eligible_route"]:
        verdict = cpu.worse(verdict, "FAIL")
        reasons.append(f"diagnostic timing only: par {par_verdict}")
    timing = {"geometry_source": "routed", "clock_mode": "propagated",
              "clock_period_ns": cpu.CLOCK_NS, "clock_uncertainty_ns": 0.5,
              "design_endpoints": ends, "rc_conditions": conditions}
    return record(flow, verdict, gates, timing, reasons)


# ------------------------------------------------------------ diagnostics
def route_plateau(par_dir: Path) -> dict:
    """Keep all observed counts and locate the final consecutive run."""
    for log in sorted(par_dir.glob("openroad-logs/*/stdout.log")):
        text = log.read_text(encoding="utf-8", errors="replace")
        if "DRT-0195" not in text:
            continue
        counts = [int(m[1]) for m in re.finditer(
            r"Completing 100% with (\d+) violations", text)]
        if not counts:
            return {}
        last = counts[-1]
        since = len(counts) - 1
        while since > 0 and counts[since - 1] == last:
            since -= 1
        return {"iterations": list(map(list, enumerate(counts))),
                "plateau_since_iteration": since, "plateau_violations": last,
                "iterations_observed": len(counts)}
    return {}


def stage_metrics(par_dir: Path, stage: str) -> dict:
    path = par_dir / f"{TOP}_{stage}_metrics.json"
    return load_json(path) if path.exists() else {}


def attempted_outline(par_dir: Path) -> dict:
    """The floorplan's core outline from the latest stage DEF klt wrote
    before the route stage ended (the outline is fixed at floorplan)."""
    for name in (f"{TOP}.def", f"{TOP}.cts.def", f"{TOP}.place.def"):
        if (par_dir / name).exists():
            out = core_outline(par_dir / name,
                               PDK_LIBS / "techlef" / f"{LIB}__nom.tlef")
            out["source"] = name
            return out
    raise ValueError("no stage DEF under the par outputs.dir")


def measure_area(flow: dict, records: dict, par_report: dict | None, utilization) -> dict:
    """Measure the outline even if sign-off failed, preserving its eligibility."""
    route = records["par"]["flow"]
    if par_report is None:
        outline = route["attempted_outline"]
        if "error" in outline:
            return blocked(flow, ["not reached: no layout outline: " + outline["error"]])
        metrics = route["floorplan_stage_metrics"]
        util = metrics.get("design__instance__utilization")
        par = {"utilization_pct": round(util * 100, 4) if util is not None else None}
        placed = {"components": metrics.get("design__instance__count__stdcell")}
    else:
        par = par_report
        placed = (par.get("power") or {}).get("placed", {})
        path = par_file(f"{TOP}.def")
        try:
            outline = core_outline(path, PDK_LIBS / "techlef" / f"{LIB}__nom.tlef")
        except (OSError, ValueError, KeyError) as exc:
            return blocked(flow, [f"no core outline: {exc}"])
        outline["source"] = path.name
    verdict, gates, reasons = area_verdict(par, outline, route["verdict"],
                                           records["drc"]["flow"]["verdict"],
                                           records["lvs"]["flow"]["verdict"])
    if par_report is None:
        reasons.insert(0, "no routed layout: the outline is the one the floorplan set, "
                       f"read from klt's {outline['source']}")
    result = dict(outline, routed=route["verdict"] == "PASS",
                  requested_utilization_pct=utilization, utilization_pct=par.get("utilization_pct"),
                  instance_count=placed.get("components"), tapcells=placed.get("tapcells"))
    return record(flow, verdict, gates, result, reasons)


# ------------------------------------------------------------ main
KLT = None
PDK_LIBS = None
ISSUE = None


def effective_par_request(over: dict) -> str:
    """The committed par request, or a copy under flow/build/effective/
    with the runner's utilization override applied and paths rebased."""
    committed = Path(BY_NAME["par"].request)
    if not over:
        return str(committed)
    doc = copy.deepcopy(par_request())
    doc["floorplan"]["utilization_pct"] = over["utilization_pct"]
    eff = smoke.EFFECTIVE_REL / committed.name
    (REPO / eff).parent.mkdir(parents=True, exist_ok=True)
    doc["netlist"] = os.path.relpath(REPO / smoke.FLOW_REL / doc["netlist"], REPO / eff.parent)
    doc["outputs"]["dir"] = os.path.relpath(REPO / smoke.FLOW_REL / doc["outputs"]["dir"], REPO / eff.parent)
    dump(REPO / eff, doc)
    return str(eff)


def json_digest(doc: dict) -> str:
    data = json.dumps(doc, sort_keys=True, separators=(",", ":")).encode()
    return hashlib.sha256(data).hexdigest()


def route_artifacts(par_dir: Path) -> dict:
    """Every route output used by sign-off or the blocked-run diagnostics."""
    paths = [par_dir / f"{TOP}.{suffix}" for suffix in
             ("gds", "def", "v", "cts.def", "place.def")]
    paths += [par_dir / f"{TOP}_{stage}_metrics.json" for stage in ("floorplan", "cts")]
    paths.extend(par_dir.glob("openroad-logs/*/stdout.log"))
    return {str(p.relative_to(par_dir)): sha256(p) for p in paths if p.is_file()}


def physical_inputs() -> dict:
    """The resolved PDK standard-cell library and every file of it, and of the
    extraction models, that the route and its sign-off read."""
    root = PDK_LIBS.parents[1]
    paths = [p for sub in ("techlef", "lef", "gds") for p in PDK_LIBS.glob(f"{sub}/*")]
    paths += [PDK_LIBS / "lib" / f"{LIB}__{c}.lib" for c in CORNERS]
    paths += root.glob("libs.tech/librelane/rules.openrcx.*")
    paths += root.glob("libs.tech/klayout/tech/*.map")  # klt's DEF-to-GDS layer map
    paths += root.glob("libs.tech/klayout/tech/*.lyt")
    return {"pdk_root": str(root.resolve()),
            "files": {str(p.relative_to(root)): sha256(p)
                      for p in sorted(paths) if p.is_file()}}


def route_inputs(req_path: Path, net: dict, versions: dict) -> dict:
    """What a route reads, fingerprinted."""
    netlist = req_path.parent / load_json(req_path)["netlist"]
    return {"request_sha256": sha256(req_path), "repaired_netlist_sha256": sha256(netlist),
            "synth_netlist_sha256": net["synth_sha"], "engines": versions,
            "physical": physical_inputs()}


def route_run(request: str, net: dict, cmd: list, env: dict, versions: dict, replay: bool):
    """-> the run observation.  Reuse the report (including a failed attempt)
    only with its own artifacts; a run whose inputs changed under it is not
    saved."""
    directory = REPO / PAR_DIR
    saved = directory / "observation.json"
    req_path = REPO / request
    req = load_json(req_path)
    if (req_path.parent / req["outputs"]["dir"]).resolve() != directory:
        raise ValueError("route output directory differs from the downstream requests")
    inputs = route_inputs(req_path, net, versions)
    if inputs["repaired_netlist_sha256"] != net["sha"]:
        raise ValueError("route request does not read the regenerated hold repair")
    if replay:
        if not saved.is_file():
            raise ValueError("no saved route observation for --from-par")
        wrapper = load_json(saved)
        run = wrapper["run"]
        if wrapper["sha256"] != json_digest(run):
            raise ValueError("saved route observation checksum differs")
        if run["inputs"] != inputs or run["artifacts"] != route_artifacts(directory):
            raise ValueError("saved route inputs or artifacts differ from this run")
    else:
        report, code, why = run_klt(cmd, env, PAR_TIMEOUT_S)
        if route_inputs(req_path, net, versions) != inputs:
            raise ValueError("route inputs changed during the run")
        artifacts = route_artifacts(directory)
        if report is not None:
            missing = [f"{TOP}.{ext}" for ext in ("def", "v", "gds")
                       if f"{TOP}.{ext}" not in artifacts]
            if missing:
                report, why = None, "missing route outputs: " + ", ".join(missing)
        run = {"inputs": inputs, "artifacts": artifacts, "report": report,
               "code": code, "why": why}
        dump(saved, {"sha256": json_digest(run), "run": run})
    return run


def main(after_route=None) -> int:
    """Run through signoff, or hand a verified route to another consumer
    while the physical build lock is still held (the routed CPU simulation)."""
    global KLT, ISSUE, PDK_LIBS
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, terminate)
    ap = argparse.ArgumentParser(description=after_route.__doc__ if after_route else __doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true",
                    help="write the committed evidence from this run")
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    ap.add_argument("--utilization", type=float, default=None,
                    help="override floorplan.utilization_pct of the committed "
                         "request for this run")
    ap.add_argument("--blocked-issue", default=None, metavar="URL",
                    help="upstream issue a BLOCKED step waits on; written "
                         "into the record with --write")
    ap.add_argument("--from-par", action="store_true",
                    help="reuse the artifacts already under the par outputs.dir "
                         "instead of running place-and-route")
    args = ap.parse_args()
    KLT = Path(args.venv) / "bin" / "klt"
    ISSUE = args.blocked_issue
    env = dict(os.environ, PDK=PDK_VARIANT)

    pin = cpu.load_module("toolchain_pin", REPO / "layout/toolchain_pin.py")
    try:
        needed = [s.command for s in STEPS if s.command in smoke.SCRUB] + ["synthesize"]
        if after_route:
            needed.append("functional-verification")
        problems = pin.check_pin(KLT, pin.load_pin(str(REPO)), needed=needed)
    except pin.PinError as exc:
        problems = [str(exc)]
    if problems:
        for p in problems:
            print(f"BLOCKED: toolchain pin: {p}")
        return EXIT["BLOCKED"]
    missing = sorted(b for b in ("yosys", "openroad") if shutil.which(b) is None)
    if missing:
        print(f"BLOCKED: host engine(s) not on PATH: {', '.join(missing)}")
        return EXIT["BLOCKED"]
    try:
        PDK_LIBS = pdk_libs(KLT, env)
    except (ValueError, OSError) as exc:
        print(f"BLOCKED: PDK discovery failed: {exc}")
        return EXIT["BLOCKED"]
    versions = engine_versions(KLT)
    print(f"toolchain: {versions['klt']}, PDK variant {PDK_VARIANT}")

    # flow_cpu clears the synthesis and hold-repair directories this run
    # writes and routes from: both runners hold the same lock.
    with cpu.build_lock():
        return run_flow(args, env, versions, after_route)


def run_flow(args, env: dict, versions: dict, after_route=None) -> int:
    if not args.from_par:
        (REPO / BUILD_REL / "par-report.json").unlink(missing_ok=True)  # legacy cache
    if not args.from_par and (REPO / PAR_DIR).exists():
        # Invalidate the previous attempt even if synthesis or the router fails.
        shutil.rmtree(REPO / PAR_DIR)
    over = {"utilization_pct": args.utilization} if args.utilization is not None else {}
    if after_route is None:
        shutil.rmtree(REPO / WORK, ignore_errors=True)
        (REPO / WORK).mkdir(parents=True)

    net = prepare_netlist(KLT, env)
    extra = {"synth_netlist_sha256": net.get("synth_sha"),
             "netlist_sha256": net.get("sha"), "hold_cells_added": net.get("cells_added"),
             "request_overrides": over}
    records = {}

    def keep(name, rec):
        records[name] = rec
        describe(name, rec)

    def fresh(name, cmd=None, code=None, elapsed=0.0, more=None):
        return flow_block(BY_NAME[name], cmd or [], code, versions, elapsed,
                          dict(extra, **(more or {})))

    def upstream_blocked(name):
        return [n for n in BY_NAME[name].needs
                if records[n]["flow"]["verdict"] == "BLOCKED"]

    if net["netlist"] is None:
        if after_route:
            print(f"BLOCKED: no hold-repaired netlist ({net['why']})")
            return EXIT["BLOCKED"]
        for step in STEPS:
            keep(step.name, blocked(fresh(step.name),
                                    [f"not reached: no hold-repaired netlist ({net['why']})"]))
    else:
        # par
        t0 = time.time()
        par_req = effective_par_request(over)
        cmd = klt_command("par", par_req)
        try:
            run = route_run(par_req, net, cmd, env, versions, args.from_par)
        except (OSError, ValueError, TypeError, KeyError) as exc:
            print(f"BLOCKED: cannot use route observation: {exc}")
            return EXIT["BLOCKED"]
        par_report, code, why = run["report"], run["code"], run["why"]
        # portable identities (names relative to the PDK and outputs.dir),
        # taken from the verified observation
        flow = fresh("par", cmd, code, time.time() - t0, {
            "physical_inputs": run["inputs"]["physical"]["files"],
            "route_artifacts": run["artifacts"]})
        if par_report is None:
            plateau, outline = route_plateau(REPO / PAR_DIR), None
            try:
                outline = attempted_outline(REPO / PAR_DIR)
            except (OSError, ValueError) as exc:
                outline = {"error": str(exc)}
            flow.update(route=plateau, attempted_outline=outline,
                        cts_stage_metrics=stage_metrics(REPO / PAR_DIR, "cts"),
                        floorplan_stage_metrics=stage_metrics(REPO / PAR_DIR, "floorplan"),
                        stop_cause=why)
            if plateau and plateau["plateau_since_iteration"] < plateau["iterations_observed"] - 1:
                why = (f"route stage produced no report: detailed routing "
                       f"plateaued at {plateau['plateau_violations']} violations "
                       f"from optimization iteration "
                       f"{plateau['plateau_since_iteration']}")
            keep("par", blocked(flow, [why]))
        else:
            verdict, gates, reasons = judge_par(par_report, net)
            keep("par", record(flow, verdict, gates, par_report, reasons))

        if after_route:
            if records["par"]["flow"]["verdict"] != "PASS":
                return worst(records)
            return after_route(records["par"], env, args.write)

        # drc, lvs, erc, in the smoke flow's order
        for name in ("drc", "lvs", "erc"):
            t0 = time.time()
            flow = fresh(name)
            blocked_in = upstream_blocked(name)
            if blocked_in:
                keep(name, blocked(flow, [f"not reached: step {n} is BLOCKED" for n in blocked_in]))
                continue
            cmd = klt_command(name, BY_NAME[name].request, gds_path() if name == "erc" else None)
            report, code, why = run_klt(cmd, env, smoke.KLT_TIMEOUT_S)
            flow = fresh(name, cmd, code, time.time() - t0)
            if report is None:
                keep(name, blocked(flow, [why]))
                continue
            verdict, gates, reasons = smoke.judge(BY_NAME[name], report)
            keep(name, record(flow, verdict, gates, report, reasons))

        # control: the routed GDS with the VDD Metal4 straps deleted
        t0 = time.time()
        flow = fresh("control", more={"control": CONTROL_MARK})
        baseline = records["lvs"]["flow"]["verdict"]
        if upstream_blocked("control"):
            keep("control", blocked(flow, ["not reached: step par is BLOCKED"]))
        elif baseline != "PASS":
            keep("control", record(flow, baseline, {"baseline_lvs": baseline}, {},
                                   ["control needs a matching unmodified LVS baseline"]))
        elif not gds_path().exists():
            keep("control", blocked(flow, [f"no routed GDS at {gds_path().relative_to(REPO)}"]))
        else:
            cmd, report, code, why, deleted = [], None, None, "", {}
            try:
                # klt resolves a request's paths against the request's own
                # directory; the control's copy lives under flow/build/
                doc = load_json(REPO / BY_NAME["lvs"].request)
                base = REPO / Path(BY_NAME["lvs"].request).parent
                for key, path in (("file", control_gds()),
                                  ("def_pins", par_file(f"{TOP}.def"))):
                    doc["layout"][key] = os.path.relpath(path, REPO / WORK)
                doc["reference"]["netlist"] = os.path.relpath(
                    base / doc["reference"]["netlist"], REPO / WORK)
                req = WORK / "request-lvs-control.json"
                dump(REPO / req, doc)
                deleted = strip_vdd_straps(gds_path(), control_gds())
                cmd = [str(KLT), "lvs", str(req), "--format", "json"]
                report, code, why = run_klt(cmd, env, smoke.KLT_TIMEOUT_S)
            except (OSError, ValueError, KeyError, ImportError) as exc:
                report, code, why = None, None, f"control GDS: {exc}"
            flow = fresh("control", cmd, code, time.time() - t0,
                         {"control": CONTROL_MARK, "deleted": deleted})
            if report is None:
                keep("control", blocked(flow, [why]))
            else:
                verdict, gates, reasons = judge_control(report, deleted, baseline)
                keep("control", record(flow, verdict, gates, report, reasons))

        utilization = over.get("utilization_pct", par_request()["floorplan"]["utilization_pct"])
        keep("area", measure_area(fresh("area"), records, par_report, utilization))

        # extracted timing: SPEF from the routed geometry, then klt sta per view
        flow = fresh("sta")
        if upstream_blocked("sta"):
            keep("sta", blocked(flow, ["not reached: step par is BLOCKED"]))
        else:
            keep("sta", extracted_timing(flow, env, records["par"]["flow"]["verdict"], net))

        # sign-off reads the same PDK and netlist as the route did
        try:
            unchanged = route_inputs(REPO / par_req, net, versions) == run["inputs"]
        except (OSError, ValueError, KeyError):
            unchanged = False
        if not unchanged:
            print("BLOCKED: route inputs changed during sign-off; nothing published")
            return EXIT["BLOCKED"]

    if args.write:
        try:
            return write(records)
        except (ValueError, OSError, KeyError) as exc:
            print(f"cannot publish physical evidence: {exc}", file=sys.stderr)
            return EXIT["FAIL"]
    return check(records)


def legacy_measurement(area: dict) -> Path:
    day = area["flow"]["generated_at"][:10]
    return REPO / "measurements" / f"cpu-core-area-{day}.json"


def measurement_bundle(records: dict) -> tuple[Path, dict]:
    """A self-contained observation. Latest per-step files may change later."""
    doc = measurement_doc(records["area"])
    doc.update(schema="gf180-adderless-cpu/measurements.core-area/2", evidence=records,
               drc_lvs_clean=all(records[n]["flow"]["verdict"] == "PASS" for n in ("drc", "lvs")))
    name = f"cpu-core-area-{doc['recorded_at']}-{json_digest(doc)}.json"
    return REPO / "measurements" / name, doc


def archive_measurement(records: dict) -> Path:
    path, doc = measurement_bundle(records)
    if not path.exists():
        dump(path, doc)
    elif load_json(path) != doc:
        raise ValueError(f"existing measurement differs at {path.name}")
    return path


def preserve_legacy_measurement() -> None:
    # The first version linked a date-only measurement to the mutable latest
    # files. Snapshot its supporting observations before replacing any of them.
    area_file = EVID / EVIDENCE["area"]
    if not area_file.exists():
        return
    area = load_json(area_file)
    if area["flow"].get("measurement") or area["flow"]["verdict"] == "BLOCKED":
        return
    legacy = legacy_measurement(area)
    if legacy.is_file():
        if load_json(legacy) != measurement_doc(area):
            raise ValueError(f"legacy measurement differs at {legacy.name}")
        archive_measurement({name: load_json(EVID / file) for name, file in EVIDENCE.items()})


def write(records: dict) -> int:
    preserve_legacy_measurement()
    area = records["area"]
    if area["flow"]["verdict"] != "BLOCKED":
        path = archive_measurement(records).relative_to(REPO)
        area["flow"]["measurement"] = str(path)
        print(f"WROTE {path}")
    # Publish the area pointer first. After an interrupted write, check()
    # detects mixed generations and a retry can replace the remaining aliases.
    for name in ("area", *(n for n in records if n != "area")):
        rec = records[name]
        path = EVID / EVIDENCE[name]
        dump(path, rec)
        print(f"WROTE {path.relative_to(REPO)} verdict={rec['flow']['verdict']}")
    rank = worst(records)
    print("flow-physical: " + ["PASS", "FAIL", "BLOCKED"][rank])
    return rank


def worst(records: dict) -> int:
    return max((RANK[r["flow"]["verdict"]] for r in records.values()), default=2)


def verify_measurement(committed: dict) -> list:
    area = committed["area"]
    if area["flow"]["verdict"] == "BLOCKED":
        return []
    link = area["flow"].get("measurement")
    if link is None:
        path, expected = legacy_measurement(area), measurement_doc(area)
    else:
        snapshot = copy.deepcopy(committed)
        del snapshot["area"]["flow"]["measurement"]
        path, expected = measurement_bundle(snapshot)
        if link != str(path.relative_to(REPO)):
            return ["area measurement does not identify the committed step records"]
    if not path.exists():
        return [f"missing measurement at {path.relative_to(REPO)}"]
    return [f"{path.name}{p}" for p in smoke.diff_paths(expected, load_json(path))]


def check(records: dict) -> int:
    """Report physical status separately. Evidence drift always exits FAIL."""
    drift, committed = [], {}
    for name, rec in records.items():
        path = EVID / EVIDENCE[name]
        try:
            old = load_json(path)
            if not isinstance(old, dict) or not isinstance(old.get("flow"), dict):
                raise ValueError("missing flow record")
            committed[name] = old
            observed = comparable(COMMAND[name], rec)
            if name == "par":
                # The original P&R evidence predates both identity maps.
                # A map in the baseline is always part of the comparison.
                for key in ("physical_inputs", "route_artifacts"):
                    if key not in old["flow"]:
                        observed["flow"].pop(key, None)
            paths = smoke.diff_paths(comparable(COMMAND[name], old), observed)
            if paths:
                drift.append(f"{name}: committed evidence FAILS to reproduce at "
                             + ", ".join(paths[:smoke.DIFF_SHOWN]))
        except (ValueError, OSError, TypeError, KeyError, IndexError) as exc:
            drift.append(f"cannot check {path.name}: {exc}")
    if len(committed) == len(records):
        try:
            drift.extend(verify_measurement(committed))
        except (ValueError, OSError, TypeError, KeyError) as exc:
            drift.append(f"cannot verify measurement: {exc}")
    rank = worst(records)
    print("flow-physical: " + ["PASS", "FAIL", "BLOCKED"][rank])
    if drift:
        for reason in drift:
            print(f"evidence drift: {reason}")
        return EXIT["FAIL"]
    print("committed evidence reproduces")
    return rank


if __name__ == "__main__":
    sys.exit(main())

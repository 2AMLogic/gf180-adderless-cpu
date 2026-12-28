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
control deletes the VDD Metal4 straps from the routed GDS and requires
that LVS power verdict to be `mismatch`.

Extracted timing.  OpenROAD extracts the routed geometry to SPEF
(`extract_parasitics` with the tech-LEF layer RC: open_pdks gf180mcuC
ships no RCX rules file).  `klt sta` times that DEF and SPEF at the five
views with `propagated_clock`, and an OpenROAD pass adds the clock-pin
slew DR-0006 also specifies and the falling `data_oe` release deadline,
as flow_cpu.py does for the netlist estimates, at both load and both
slew endpoints (four electrical views per corner).  A miss is recorded;
a missing measurement blocks.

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
import subprocess
import sys
import time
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
EXTRACTOR = ("openroad extract_parasitics over the routed DEF with the "
             "tech-LEF layer RC of gf180mcu_fd_sc_mcu7t5v0__nom.tlef (open_pdks "
             "gf180mcuC ships no RCX rules file)")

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
VOLATILE_EXTRA = [["flow", "stop_cause"], ["flow", "route_iterations_observed"]]


# ----------------------------------------------------------------- helpers
def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def rtl_hashes() -> dict:
    return {rel: sha256(REPO / rel) for rel in RTL}


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def dump(path: Path, doc: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")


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
    for path in smoke.VOLATILE + VOLATILE_EXTRA:
        smoke.drop(out, path)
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


def run_klt(cmd: list, env: dict, timeout: int):
    """-> (report | None, exit | None, why-not); as smoke.run_klt with a
    caller-given timeout."""
    try:
        proc = subprocess.run(cmd, cwd=str(REPO), env=env, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, None, f"klt did not complete within {timeout}s"
    except OSError as exc:
        return None, None, f"cannot run klt: {exc}"
    report = None
    for stream in (proc.stdout, proc.stderr):
        try:
            report = json.loads(stream)
            break
        except json.JSONDecodeError:
            continue
    if not isinstance(report, dict):
        return None, proc.returncode, (
            f"klt exit {proc.returncode} with no JSON report: "
            f"{smoke.tail(proc.stdout[-600:] + proc.stderr[-600:])}")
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
    global PDK_LIBS
    na = cpu.load_module("check_no_adder", REPO / "tools/check_no_adder.py")
    PDK_LIBS = pdk = pdk_libs(klt, env)
    work = REPO / BUILD_REL / "synth-cpu"
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(parents=True)
    resp, _, why = cpu.run(
        [str(klt), "synthesize", "flow/request-synth-cpu.json", "--pdk",
         PDK_VARIANT, "--format", "json"], env)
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
    found = subprocess.run(
        [str(klt), "pdk", "find", "--format", "json", "--pdk", PDK_VARIANT],
        capture_output=True, text=True, env=env, check=True).stdout
    return Path(json.loads(found)["root"]) / PDK_VARIANT / "libs.ref" / LIB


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
def judge_par(report: dict, identity: list) -> tuple:
    """Gate 1 as the smoke flow reads it, plus: the route must be complete
    (no unrouted net, no routing DRC violation) and the netlist must be the
    committed hold repair."""
    verdict, gates, reasons = smoke.judge(BY_NAME["par"], report)
    cong = report.get("congestion") or {}
    completeness = cong.get("completeness") or {}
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


def judge_control(report: dict) -> tuple:
    """The severed layout must fail the supply gate: the LVS power/ground
    verdict is `mismatch`.  A layout klt could not read is BLOCKED."""
    pc = report.get("power_connectivity") or {}
    gates = {"status": report.get("status"),
             "power_connectivity": pc.get("status")}
    if gates["power_connectivity"] == "mismatch":
        return "PASS", gates, []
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


def area_verdict(par: dict, outline: dict, drc: str, lvs: str) -> tuple:
    """DR-0006 row 10: the placement core outline against the target, the
    fallback and the stretch.  Only a DRC-clean, LVS-matched layout
    establishes an achieved area; otherwise the outline is the attempted
    one and that is a failure."""
    mm2 = outline["core_width_um"] * outline["core_height_um"] / 1e6
    clean = drc == "PASS" and lvs == "PASS" and outline.get("routed", True)
    gates = {"core_area_mm2": round(mm2, 6),
             "klt_core_area_um2": par.get("core_area_um2"),
             "klt_die_area_um2": par.get("die_area_um2"),
             "within_target": mm2 <= TARGET_MM2["target"],
             "within_fallback": mm2 <= TARGET_MM2["fallback"],
             "within_stretch": mm2 <= TARGET_MM2["stretch"],
             "establishes_achieved_area": clean}
    reasons = []
    if not clean:
        reasons.append("attempted outline only: drc "
                       f"{drc}, lvs {lvs}; no achieved area")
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
    for shape in list(top.shapes(metal4).each()):
        box = shape.bbox()
        w, h = box.width() * layout.dbu, box.height() * layout.dbu
        if STRAP_WIDTH_UM[0] < w < STRAP_WIDTH_UM[1] and h > STRAP_MIN_HEIGHT_UM:
            cx = (box.left + box.right) / 2 * layout.dbu
            if any(abs(cx - x) < 0.01 for x in vdd_x):
                deleted.append([round(v * layout.dbu, 3) for v in
                                (box.left, box.bottom, box.right, box.top)])
                top.shapes(metal4).erase(shape)
            else:
                kept += 1
    layout.write(str(dst))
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
def extraction_script(path: Path) -> list:
    libs = PDK_LIBS
    return [f"read_liberty {libs / 'lib' / (LIB + '__tt_025C_5v00.lib')}",
            f"read_lef {libs / 'techlef' / (LIB + '__nom.tlef')}",
            f"read_lef {libs / 'lef' / (LIB + '.lef')}",
            f"read_def {par_file(TOP + '.def')}",
            "define_process_corner -ext_model_index 0 lef_rc",
            "extract_parasitics", f"write_spef {path}"]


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


def routed_script(corner: str, spef, load_pf: float, slew_ns: float) -> list:
    """flow_cpu.timing_script's constraints over the routed DEF (with the
    extracted SPEF when there is one), a propagated clock and the
    clock-pin slew."""
    cons = cpu.sdc(load_pf, slew_ns)
    return [
        f"# view {corner}",
        f"read_liberty {PDK_LIBS / 'lib' / (LIB + '__' + corner + '.lib')}",
        f"read_lef {PDK_LIBS / 'techlef' / (LIB + '__nom.tlef')}",
        f"read_lef {PDK_LIBS / 'lef' / (LIB + '.lef')}",
        f"read_def {par_file(TOP + '.def')}",
        *([f"read_spef {spef}"] if spef is not None else []),
        "set_cmd_units -time ns -capacitance pF",
        f"create_clock -name clk -period {cpu.CLOCK_NS} [get_ports clk]",
        "set_propagated_clock [get_clocks clk]",
        f"set_clock_transition {cons['input_transition_ns']} [get_clocks clk]",
        f"set_clock_uncertainty -setup {cons['clock_uncertainty_ns']} [get_clocks clk]",
        f"set_clock_uncertainty -hold {cons['clock_uncertainty_ns']} [get_clocks clk]",
        *[f"set_input_delay -{b} {d[b + '_ns']} -clock clk [get_ports {{{p}}}]"
          for p, d in cons["input_delays"].items() for b in ("min", "max")],
        *[f"set_output_delay -{b} {d[b + '_ns']} -clock clk [get_ports {{{p}}}]"
          for p, d in cons["output_delays"].items() for b in ("min", "max")],
        "set_input_transition "
        f"{cons['input_transition_ns']} [lsearch -inline -all -not "
        "-exact [all_inputs] [get_ports clk]]",
        f"set_load {cons['output_load_pf']} [all_outputs]",
        "set_false_path -from [get_ports irq]"]


def routed_views(spef: Path, work: Path) -> dict:
    """The OpenROAD clock-slew pass: worst setup, worst hold and the
    falling data_oe release per corner at each electrical view, keyed
    '<corner>|<load>-<slew>'."""
    out = {}
    for load in LOADS_PF:
        for slew in SLEWS_NS:
            for corner in CORNERS:
                sdir = work / f"view-{corner}-{load}-{slew}"
                sdir.mkdir(parents=True, exist_ok=True)
                script = sdir / "view.tcl"
                lines = routed_script(corner, spef, load, slew)
                paths = {mode: sdir / f"{mode}.json" for mode in ("max", "min")}
                release = sdir / "release.json"
                lines += [f"report_checks -path_delay {mode} -format json > {path}"
                          for mode, path in paths.items()]
                lines += [
                    f"set_output_delay -max -fall {cpu.CLOCK_NS - cpu.OUT_RELEASE_NS} "
                    "-clock clk [get_ports data_oe]",
                    "report_checks -path_delay max -fall_to [get_ports data_oe] "
                    f"-format json > {release}"]
                script.write_text("\n".join(lines) + "\n", encoding="utf-8")
                for path in (release, *paths.values()):
                    path.unlink(missing_ok=True)
                error = cpu.run_openroad(script)
                if error:
                    out[f"{corner}|{load}-{slew}"] = {"status": "error", "error": error}
                    continue
                view = {"status": "ok"}
                for mode, path in paths.items():
                    try:
                        view[mode] = cpu.worst_check(path, mode)
                    except (OSError, ValueError, KeyError, TypeError) as exc:
                        view[mode] = {"status": "error", "error": str(exc)}
                try:
                    check, = json.loads(release.read_text())["checks"]
                    if check["path_type"] != "max" or check["endpoint"] != "data_oe" \
                            or not all(cpu.number(check[f]) for f in
                                       ("data_arrival_time", "required_time", "slack")):
                        raise ValueError("missing or invalid data_oe release timing")
                    view["data_oe_release"] = {
                        "status": "ok", "startpoint": check["startpoint"],
                        "arrival_ns": round(check["data_arrival_time"] * 1e9, 6),
                        "required_ns": round(check["required_time"] * 1e9, 6),
                        "slack_ns": round(check["slack"] * 1e9, 9)}
                except (OSError, ValueError, KeyError, TypeError) as exc:
                    view["data_oe_release"] = {"status": "error", "error": str(exc)}
                out[f"{corner}|{load}-{slew}"] = view
    return out


def judge_sta(report: dict, views: dict, label: str, extracted: bool) -> tuple:
    """Every view must carry a setup and a hold reading with propagated
    clocks, no unexplained unconstrained endpoint and, when the parasitics
    are extracted, a complete SPEF annotation; and the clock-slew pass
    its three readings.  Misses are failures, missing readings block."""
    missing, misses = [], []
    if report.get("status") != "ok":
        missing.append(f"status {report.get('status')!r}")
    if report.get("clock_mode") != "propagated":
        missing.append(f"clock_mode {report.get('clock_mode')!r}")
    corners = report.get("corners") or []
    if sorted(c.get("corner") for c in corners) != sorted(CORNERS):
        missing.append(f"views returned {[c.get('corner') for c in corners]}")
    for c in corners:
        corner = c.get("corner")
        ann = c.get("spef_annotation") or {}
        if extracted and ann.get("annotation_complete") is not True:
            missing.append(f"{corner}: SPEF annotation incomplete "
                           f"({ann.get('design_nets_annotated')}/"
                           f"{ann.get('design_nets_total')} design nets)")
        comp = c.get("constraint_completeness") or {}
        if comp.get("status") != "complete":
            sample = json.dumps((comp.get("unconstrained_endpoints") or {}).get("sample"))
            missing.append(f"{corner}: constraint completeness "
                           f"{comp.get('status')}: {sample}")
        for key in ("worst_setup_path", "worst_hold_path"):
            path = c.get(key) or {}
            value = path.get("slack_ns")
            if path.get("status") != "ok" or not cpu.number(value):
                missing.append(f"{corner}: no {key} measurement ({path.get('status')})")
            elif value < 0:
                misses.append(f"{corner}: {key} {path.get('startpoint')} -> "
                              f"{path.get('endpoint')} slack {value:.3f} ns")
        view = views.get(f"{corner}|{label}") or {}
        if view.get("status") == "error":
            missing.append(f"{corner}: clock-slew pass: {view.get('error')}")
        for key, name in (("max", "setup"), ("min", "hold"), ("data_oe_release", "data_oe release")):
            path = view.get(key) or {}
            value = path.get("slack_ns")
            if path.get("status") != "ok" or not cpu.number(value):
                missing.append(f"{corner}: no clock-slew {name} reading")
            elif value < 0:
                misses.append(f"{corner}: clock-slew {name} "
                              f"{path.get('startpoint')} -> {path.get('endpoint', 'data_oe')} "
                              f"slack {value:.3f} ns")
    return ("BLOCKED" if missing else "FAIL" if misses else "PASS"), missing + misses


# ------------------------------------------------------------ diagnostics
def route_plateau(par_dir: Path) -> dict:
    """The detailed-route optimization iterations from the route stage's
    OpenROAD log, cut at the first iteration that reached the last count
    seen: {iterations: [[i, violations]...], plateau_since_iteration,
    plateau_violations, iterations_observed}.  The iterations up to the
    plateau are the design's; how long the router was left at the plateau
    is the run's."""
    for log in sorted(par_dir.glob("openroad-logs/*/stdout.log")):
        text = log.read_text(encoding="utf-8", errors="replace")
        if "DRT-0195" not in text:
            continue
        counts = [int(m[1]) for m in re.finditer(
            r"Completing 100% with (\d+) violations", text)]
        if not counts:
            return {}
        last = counts[-1]
        since = counts.index(last)
        return {"iterations": [[i, n] for i, n in enumerate(counts[:since + 1])],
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


def main() -> int:
    global KLT, PDK_LIBS
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawTextHelpFormatter)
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
    global ISSUE
    KLT = Path(args.venv) / "bin" / "klt"
    ISSUE = args.blocked_issue
    env = dict(os.environ, PDK=PDK_VARIANT)

    pin = cpu.load_module("toolchain_pin", REPO / "layout/toolchain_pin.py")
    try:
        problems = pin.check_pin(KLT, pin.load_pin(str(REPO)),
                                 needed=[s.command for s in STEPS if s.command in smoke.SCRUB]
                                 + ["synthesize"])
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
    versions = engine_versions(KLT)
    print(f"toolchain: {versions['klt']}, PDK variant {PDK_VARIANT}")

    over = {"utilization_pct": args.utilization} if args.utilization is not None else {}
    shutil.rmtree(REPO / WORK, ignore_errors=True)
    (REPO / WORK).mkdir(parents=True)

    net = prepare_netlist(KLT, env)
    identity = identity_reasons(net) if net["netlist"] else []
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
        for step in STEPS:
            keep(step.name, blocked(fresh(step.name),
                                    [f"not reached: no hold-repaired netlist ({net['why']})"]))
    else:
        # par
        t0 = time.time()
        par_req = effective_par_request(over)
        saved = REPO / BUILD_REL / "par-report.json"
        if args.from_par and (REPO / PAR_DIR).exists():
            # a saved run's artifacts (and report, when it produced one)
            # reused as this step's, instead of running place-and-route
            cmd = klt_command("par", par_req)
            if saved.exists():
                report, code, why = load_json(saved), 0, ""
            else:
                report, code, why = None, None, (
                    "klt place-and-route produced no report (saved run ended "
                    "without one)")
        else:
            shutil.rmtree(REPO / PAR_DIR, ignore_errors=True)
            cmd = klt_command("par", par_req)
            report, code, why = run_klt(cmd, env, PAR_TIMEOUT_S)
            if report is not None:
                dump(saved, report)
        flow = fresh("par", cmd, code, time.time() - t0)
        if report is None:
            plateau, outline = route_plateau(REPO / PAR_DIR), None
            try:
                outline = attempted_outline(REPO / PAR_DIR)
            except (OSError, ValueError) as exc:
                outline = {"error": str(exc)}
            flow.update(route=plateau, attempted_outline=outline,
                        cts_stage_metrics=stage_metrics(REPO / PAR_DIR, "cts"),
                        floorplan_stage_metrics=stage_metrics(REPO / PAR_DIR, "floorplan"),
                        stop_cause=why)
            if plateau:
                why = (f"route stage produced no report: detailed routing "
                       f"plateaued at {plateau['plateau_violations']} violations "
                       f"from optimization iteration "
                       f"{plateau['plateau_since_iteration']}")
            keep("par", blocked(flow, [why]))
        else:
            verdict, gates, reasons = judge_par(report, identity)
            keep("par", record(flow, verdict, gates, report, reasons))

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
        if upstream_blocked("control"):
            keep("control", blocked(flow, ["not reached: step par is BLOCKED"]))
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
                verdict, gates, reasons = judge_control(report)
                keep("control", record(flow, verdict, gates, report, reasons))

        # area: the DR-0006 row-10 core outline.  With a routed DEF it is
        # the routed placement core; when the route did not complete it is
        # the attempted outline, from the last stage DEF klt wrote (the
        # outline is fixed at floorplan), and it establishes nothing.
        flow = fresh("area")
        if records["par"]["flow"]["verdict"] == "BLOCKED" \
                and "error" in (records["par"]["flow"].get("attempted_outline") or {}):
            keep("area", blocked(flow, ["not reached: no layout outline: "
                                        + records["par"]["flow"]["attempted_outline"]["error"]]))
        else:
            try:
                if records["par"]["flow"]["verdict"] != "BLOCKED":
                    par = load_json(REPO / BUILD_REL / "par-report.json")
                    outline = core_outline(par_file(f"{TOP}.def"),
                                           PDK_LIBS / "techlef" / f"{LIB}__nom.tlef")
                    outline["source"] = f"{TOP}.def"
                    routed = True
                else:
                    fp = stage_metrics(REPO / PAR_DIR, "floorplan")
                    util = fp.get("design__instance__utilization")
                    par = {"utilization_pct": round(util * 100, 4) if util else None,
                           "power": {"placed": {"components": fp.get(
                               "design__instance__count__stdcell")}}}
                    outline = attempted_outline(REPO / PAR_DIR)
                    routed = False
                placed = (par.get("power") or {}).get("placed", {})
                extra_area = {}
                if not routed:
                    extra_area = {"requested_utilization_pct": par_request()[
                        "floorplan"]["utilization_pct"]}
                verdict, gates, reasons = area_verdict(
                    par, outline, records["drc"]["flow"]["verdict"],
                    records["lvs"]["flow"]["verdict"])
                if not routed:
                    reasons.insert(0, "no routed layout: the outline is the one "
                                 "the floorplan set, read from klt's "
                                 f"{outline['source']}")
                    verdict = "FAIL"
                keep("area", record(flow, verdict, gates,
                                    dict(outline, routed=routed,
                                         utilization_pct=par.get("utilization_pct"),
                                         instance_count=placed.get("components"),
                                         tapcells=placed.get("tapcells"),
                                         **extra_area),
                                    reasons))
            except (OSError, ValueError, KeyError) as exc:
                keep("area", blocked(flow, [f"no core outline: {exc}"]))

        # extracted timing: SPEF from the routed geometry, then klt sta per view
        flow = fresh("sta")
        if upstream_blocked("sta"):
            keep("sta", blocked(flow, ["not reached: step par is BLOCKED"]))
        else:
            spef = REPO / WORK / f"{TOP}.spef"
            script = REPO / WORK / "extract.tcl"
            script.write_text("\n".join(extraction_script(spef)) + "\n", encoding="utf-8")
            spef.unlink(missing_ok=True)
            error = cpu.run_openroad(script)
            if error and not SHORT_IN_ROUTE.search(error):
                keep("sta", blocked(flow, [f"extraction: {error}"]))
            elif not error and not spef.exists():
                keep("sta", blocked(flow, ["extraction: no SPEF written"]))
            else:
                # OpenRCX orders each net's wires before it extracts, and
                # refuses a DEF whose nets short: the readings below are
                # then propagated-clock estimates over the routed DEF, and
                # the step records that there are no extracted ones.
                extracted = error == ""
                if not extracted:
                    spef = None
                    print(f"  extraction failed on the routed DEF: {error.strip()[:160]}")
                timing = {"spef_sha256": sha256(spef) if extracted else None,
                          "geometry_source": "routed",
                          "clock_mode": "propagated", "clock_period_ns": cpu.CLOCK_NS,
                          "clock_uncertainty_ns": 0.5, "extraction": EXTRACTOR,
                          "parasitics": "extracted" if extracted else "estimate_only",
                          "extraction_error": None if extracted else error.strip()[-400:],
                          "views": []}
                reasons = [] if extracted else [
                    "no extracted parasitics: the routed DEF's shorts stop "
                    "OpenRCX (order_wires); the readings are propagated-clock "
                    "estimates over the routed DEF"]
                failed = False
                for load in LOADS_PF:
                    if failed:
                        break
                    for slew in SLEWS_NS:
                        sdir = REPO / WORK / f"sta-{load}-{slew}"
                        req = sta_request(sdir / "request.json", spef, load, slew)
                        cmd = [str(KLT), "sta", str(req), "--pdk", PDK_VARIANT, "--format", "json"]
                        report, code, why = run_klt(cmd, env, smoke.KLT_TIMEOUT_S)
                        label = f"{load}-{slew}"
                        if report is None:
                            reasons.append(f"{label}: {why}")
                            timing["views"].append({"load_pf": load, "input_transition_ns": slew,
                                                    "verdict": "BLOCKED", "reasons": [why]})
                            failed = True
                            break
                        for corner in report.get("corners") or []:
                            smoke.drop(corner, ["engine_log"])
                        views = routed_views(spef, sdir)
                        verdict, why = judge_sta(report, views, label, extracted)
                        reasons += [f"{label}: {r}" for r in why]
                        timing["views"].append({"load_pf": load, "input_transition_ns": slew,
                                                "klt_sta": report, "clock_slew_pass": views,
                                                "verdict": verdict})
                        print(f"  sta {label}: {verdict} " + "; ".join(why[:3]))
                verdict = ("BLOCKED" if any(v.get("verdict") == "BLOCKED" for v in timing["views"])
                           else "FAIL" if reasons else "PASS")
                keep("sta", record(flow, verdict,
                                   {"views": len(timing["views"]), "misses": len(reasons)},
                                   timing, reasons))

    if args.write:
        return write(records)
    return check(records)


def write(records: dict) -> int:
    EVID.mkdir(parents=True, exist_ok=True)
    for name, rec in records.items():
        path = EVID / EVIDENCE[name]
        dump(path, rec)
        print(f"WROTE {path.relative_to(REPO)} verdict={rec['flow']['verdict']}")
    if records["area"]["flow"]["verdict"] != "BLOCKED":
        path = REPO / "measurements" / f"cpu-core-area-{records['area']['flow']['generated_at'][:10]}.json"
        dump(path, measurement_doc(records["area"]))
        print(f"WROTE {path.relative_to(REPO)}")
    rank = worst(records)
    print("flow-physical: " + ["PASS", "FAIL", "BLOCKED"][rank])
    return rank


def worst(records: dict) -> int:
    return max((RANK[r["flow"]["verdict"]] for r in records.values()), default=2)


def check(records: dict) -> int:
    """Check mode: every committed record must reproduce; an unmet gate is
    still a failure whatever the evidence says."""
    rank = worst(records)
    for name, rec in records.items():
        if rec["flow"]["verdict"] == "BLOCKED":
            continue
        path = EVID / EVIDENCE[name]
        if not path.exists():
            print(f"BLOCKED: no committed evidence at {path.relative_to(REPO)} (run with --write)")
            return EXIT["BLOCKED"]
        committed = load_json(path)
        old = committed.get("flow") or {}
        if old.get("rtl_sha256") != rtl_hashes():
            rank = max(rank, 1)
            print(f"{name}: committed evidence names different RTL")
            continue
        if old.get("verdict") == "BLOCKED":
            rank = max(rank, 1)
            print(f"{name}: committed evidence is BLOCKED but the step now reaches "
                  f"{rec['flow']['verdict']}; regenerate it")
            continue
        paths = smoke.diff_paths(comparable(COMMAND[name], committed),
                                 comparable(COMMAND[name], rec))
        if paths:
            rank = max(rank, 1)
            shown = ", ".join(paths[:smoke.DIFF_SHOWN])
            print(f"{name}: committed evidence FAILS to reproduce at {shown}")
    print("flow-physical: " + ["PASS", "FAIL", "BLOCKED"][rank])
    return rank


if __name__ == "__main__":
    sys.exit(main())

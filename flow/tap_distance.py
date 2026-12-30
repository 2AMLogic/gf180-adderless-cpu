#!/usr/bin/env python3
"""Measure DF.13_MV / DF.14_MV on the routed placement: the largest distance from
any point of a source/drain diffusion to the nearest tap of its own well.

`klt drc --deck gf180mcu` only approximates these rules (it selects whole
active polygons that miss the tap reach, so it under-reports), and the
request's 18 um tap pitch is wider than the 15 um reach, so the deck's
`clean` does not answer the question.  This measurement does.

  PMOS  COMP & Pplus inside Nwell, to COMP & Nplus in the same Nwell polygon
  NMOS  COMP & Nplus outside Nwell, to COMP & Pplus outside Nwell

The layout measured is the routed DEF's placement (taps and fillers
included) filled with the PDK standard-cell GDS, which holds all the
diffusion, well and contact geometry; routing draws none of it.

A tap counts only if a contact lands on it.  The distance is `klt
tap-distance`'s (the pinned klt): straight-line, its verdict and
`max_um` a proven upper bound on the true worst distance.  The control
removes every filltie instance and must fail.

Straight-line distance can cross a gap in a concave N-well, so PMOS has a
second gate, DF.13_MV's own construction: the contacted taps grown in
0.5 um steps to 15 um, clipped to N-well after each step (as the pinned
klt's deck does).  No PMOS diffusion area may lie outside that reach.

Run with the pinned venv's interpreter after flow/flow_physical.py has
routed the core: check mode compares flow/evidence/cpu-tap-distance.json,
`--write` records it.  Exit 0 PASS, 1 FAIL or drift, 2 BLOCKED.
"""
import argparse
import hashlib
import importlib.util
import json
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEF = REPO / "flow/build/par-cpu/adderless_core.def"
CELL_GDS = ("libs.ref/gf180mcu_fd_sc_mcu7t5v0/gds/"
            "gf180mcu_fd_sc_mcu7t5v0.gds")
PAR = REPO / "flow/evidence/cpu-par.json"
EVIDENCE = REPO / "flow/evidence/cpu-tap-distance.json"
LIMIT_UM = 15.0
STEP_UM = 0.5
TAP_CELL = "__filltie"
LAYERS = {"comp": (22, 0), "nwell": (21, 0), "pplus": (31, 0),
          "nplus": (32, 0), "contact": (33, 0), "dnwell": (12, 0)}


def well_uncovered(pdiff, taps, nwell, dbu: float):
    """PMOS diffusion outside the taps' reach, grown in STEP_UM steps and
    clipped to the N-well after each one."""
    step = round(STEP_UM / dbu)
    reach = taps & nwell
    for _ in range(round(LIMIT_UM / STEP_UM)):
        reach = reach.sized(step, 1).merged() & nwell
    return (pdiff - reach).merged()


def measure(db, klt: Path, layout, top, work: Path) -> dict:
    """-> per device type: `klt tap-distance`'s reading over the derived
    diffusion, contacted-tap and N-well layers."""
    def read(name):
        index = layout.find_layer(*LAYERS[name])
        if index is None:
            return db.Region()
        region = db.Region(top.begin_shapes_rec(index))
        region.merge()
        return region

    # no deep N-well: every P-well (LVPWELL drawn or not) is the one substrate
    if not read("dnwell").is_empty():
        raise ValueError("dnwell present: the two-well reading does not apply")
    comp, nwell, contact = read("comp"), read("nwell"), read("contact")
    nplus, pplus = comp & read("nplus"), comp & read("pplus")

    def contacted(region):
        return region.merged().interacting(contact)

    regions = (pplus & nwell, contacted(nplus & nwell),
               nplus - nwell, contacted(pplus - nwell), nwell)
    derived = db.Layout()
    derived.dbu = layout.dbu
    cell = derived.create_cell("derived")
    for number, region in enumerate(regions, 1):
        cell.shapes(derived.layer(number, 0)).insert(region)
    gds = work / "derived.gds"
    derived.write(str(gds))
    queries = {"pmos": ["--subject", "1/0", "--taps", "2/0", "--island", "5/0"],
               "nmos": ["--subject", "3/0", "--taps", "4/0"]}
    result = {}
    for kind, query in queries.items():
        run = subprocess.run(
            [str(klt), "tap-distance", str(gds), *query, "--max-distance-um",
             str(LIMIT_UM), "--format", "json"], capture_output=True, text=True)
        if run.returncode not in (0, 3, 4):  # pass, fail, unsupported
            raise ValueError(f"klt tap-distance: exit {run.returncode}: {run.stderr}")
        report = json.loads(run.stdout)
        islands = report.get("islands") or []
        wells = [i for i in islands if i["status"] != "no_subject"]
        reading = report.get("measurement") or {}
        result[kind] = {
            "status": report["status"], "reason": report.get("reason"),
            "wells": len(wells) if "--island" in query else 1,
            "untapped": sum(v["kind"] == "no_tap" for v in report["violations"]),
            "max_um": reading.get("measured_max_distance_um")}
    uncovered = well_uncovered(regions[0].merged(), regions[1], nwell, layout.dbu)
    result["pmos"]["uncovered_um2"] = round(uncovered.area() * layout.dbu ** 2, 6)
    return result


def passes(reading: dict) -> bool:
    return (all(r["status"] == "pass" for r in reading.values())
            and reading["pmos"]["uncovered_um2"] == 0)


def control_fails(reading: dict) -> bool:
    """The no-tap control must fail for want of taps, not for any reason."""
    return (reading["pmos"]["status"] == "fail"
            and (reading["nmos"]["status"] == "fail"
                 or reading["nmos"]["reason"] == "taps_empty"))


def remove_taps(layout, top) -> int:
    doomed = [i for i in top.each_inst()
              if layout.cell(i.cell_index).name.endswith(TAP_CELL)]
    count = sum(i.size() for i in doomed)
    for inst in doomed:
        inst.delete()
    return count


def place(db, def_text: str, cells: Path):
    """-> (layout, top): every DEF component as its standard-cell GDS, its
    PR boundary (layer 0/0) on the DEF location."""
    source = db.Layout()
    source.read(str(cells))
    layout = db.Layout()
    layout.dbu = source.dbu
    top, copies = layout.create_cell("placement"), {}
    units = int(re.search(r"UNITS DISTANCE MICRONS (\d+)", def_text)[1])
    section = def_text.split("\nCOMPONENTS ")[1].split("END COMPONENTS")[0]
    declared = int(section.split()[0])
    orientations = {"N": (0, False), "S": (2, False),
                    "FS": (0, True), "FN": (2, True)}
    placed = re.findall(r"-\s+\S+\s+(\S+)[^;]*?(?:PLACED|FIXED)\s+\(\s*"
                        r"(-?\d+)\s+(-?\d+)\s*\)\s+(\w+)", section)
    if len(placed) != declared:
        raise ValueError(f"read {len(placed)} of {declared} components")
    for name, x, y, orientation in placed:
        if name not in copies:
            cell = layout.create_cell(name)
            cell.copy_tree(source.cell(name))
            boundary = db.Region(cell.begin_shapes_rec(layout.find_layer(0, 0)))
            copies[name] = (cell.cell_index(), boundary.bbox())
        index, boundary = copies[name]
        angle, mirror = orientations[orientation]
        box = boundary.transformed(db.Trans(angle, mirror, 0, 0))
        shift = db.Trans(angle, mirror,
                         round(int(x) / units / layout.dbu) - box.left,
                         round(int(y) / units / layout.dbu) - box.bottom)
        top.insert(db.CellInstArray(index, shift))
    return layout, top


def evaluate(db, klt: Path, def_path: Path, cells: Path) -> dict:
    """Each input is read once: the bytes hashed are the bytes measured."""
    def_bytes, cell_bytes = def_path.read_bytes(), cells.read_bytes()
    with tempfile.TemporaryDirectory(prefix="tap-distance-") as scratch:
        work = Path(scratch)
        (work / "cells.gds").write_bytes(cell_bytes)
        layout, top = place(db, def_bytes.decode(), work / "cells.gds")
        reading = measure(db, klt, layout, top, work)
        removed = remove_taps(layout, top)
        control = measure(db, klt, layout, top, work)
    ok = passes(reading) and removed > 0 and control_fails(control)
    return {"verdict": "PASS" if ok else "FAIL", "limit_um": LIMIT_UM,
            "def_sha256": hashlib.sha256(def_bytes).hexdigest(),
            "cell_gds_sha256": hashlib.sha256(cell_bytes).hexdigest(),
            "reading": reading,
            "control": {"tap_instances_removed": removed, "reading": control}}


def pinned_version(klt: Path) -> str:
    """The version token of `klt`, after the repo's shared pin check;
    ValueError when it is not the pinned install."""
    spec = importlib.util.spec_from_file_location(
        "toolchain_pin", REPO / "layout/toolchain_pin.py")
    pin = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(pin)
    try:
        problems = pin.check_pin(str(klt), pin.load_pin(str(REPO)),
                                 needed=["tap-distance"])
        if not problems:
            return pin.klt_version(str(klt))
    except pin.PinError as exc:
        problems = [str(exc)]
    raise ValueError("toolchain pin: " + "; ".join(problems))


def run(db, klt: Path, cells: Path, write: bool) -> int:
    """Check the pin, measure, check against cpu-par.json and publish.  The caller holds the
    physical runner's build lock, so neither DEF nor record moves meanwhile."""
    for path in (DEF, cells):
        if not path.exists():
            print(f"BLOCKED: no {path}")
            return 2
    try:
        version = pinned_version(klt)
    except ValueError as exc:
        print(f"BLOCKED: {exc}")
        return 2
    recorded = json.loads(PAR.read_text())["flow"]
    record = {"provenance": {"klt_version": version},
              **evaluate(db, klt, DEF, cells)}
    print(json.dumps(record, indent=2))
    if (record["def_sha256"] != recorded["route_artifacts"][DEF.name]
            or record["cell_gds_sha256"] != recorded["physical_inputs"][CELL_GDS]):
        print(f"FAIL: DEF or cell GDS is not what {PAR.name} records")
        return 1
    if write:
        EVIDENCE.write_text(json.dumps(record, indent=2) + "\n")
    elif not EVIDENCE.exists() or json.loads(EVIDENCE.read_text()) != record:
        print(f"FAIL: drift against {EVIDENCE.relative_to(REPO)}")
        return 1
    return 0 if record["verdict"] == "PASS" else 1


def cell_gds(klt: Path, pdk_root) -> Path:
    """The standard-cell GDS: under `pdk_root` when given, else where the
    physical runner's klt discovery finds the PDK."""
    if pdk_root:
        return Path(pdk_root) / "gf180mcuC" / CELL_GDS
    sys.path.insert(0, str(REPO / "flow"))
    import flow_physical

    libs = flow_physical.pdk_libs(
        klt, dict(os.environ, PDK=flow_physical.PDK_VARIANT))
    return libs / "gds" / Path(CELL_GDS).name


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--pdk-root", help="directory holding gf180mcuC "
                    "(default: where `klt pdk find` puts it)")
    args = ap.parse_args()
    import klayout.db as db

    sys.path.insert(0, str(REPO / "flow"))
    import flow_cpu

    klt = Path(sys.executable).parent / "klt"
    try:
        cells = cell_gds(klt, args.pdk_root)
    except (OSError, ValueError) as exc:
        print(f"BLOCKED: {exc}")
        return 2
    with flow_cpu.build_lock():
        return run(db, klt, cells, args.write)


if __name__ == "__main__":
    sys.exit(main())

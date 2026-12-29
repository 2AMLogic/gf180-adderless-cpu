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

A tap counts only if a contact lands on it.  Distance is straight-line,
tap discs are inscribed 256-gons (the reading errs long, by < 0.002 um),
and the maximum is found by bisection to 0.001 um.  The control removes
every filltie instance and must fail.

Run with the pinned venv's interpreter after flow/flow_physical.py has
routed the core: check mode compares flow/evidence/cpu-tap-distance.json,
`--write` records it.  Exit 0 PASS, 1 FAIL or drift, 2 BLOCKED.
"""
import argparse
import hashlib
import json
import math
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
DEF = REPO / "flow/build/par-cpu/adderless_core.def"
CELL_GDS = ("libs.ref/gf180mcu_fd_sc_mcu7t5v0/gds/"
            "gf180mcu_fd_sc_mcu7t5v0.gds")
PAR = REPO / "flow/evidence/cpu-par.json"
EVIDENCE = REPO / "flow/evidence/cpu-tap-distance.json"
LIMIT_UM = 15.0
SEARCH_UM = 100.0
TAP_CELL = "__filltie"
LAYERS = {"comp": (22, 0), "nwell": (21, 0), "pplus": (31, 0),
          "nplus": (32, 0), "contact": (33, 0), "dnwell": (12, 0)}


def inflate(db, taps, radius: int):
    """The points within `radius` dbu of any of the `taps` polygons."""
    ring = [(radius * math.cos(2 * math.pi * i / 256),
             radius * math.sin(2 * math.pi * i / 256)) for i in range(256)]
    out = db.Region()
    for part in taps.decompose_trapezoids_to_region().each():
        points = [db.Point(round(p.x + dx), round(p.y + dy))
                  for p in part.each_point_hull() for dx, dy in ring]
        out.insert(db.Polygon(hull(db, points)))
    return out.merged()


def hull(db, points: list) -> list:
    """Convex hull (monotone chain)."""
    pts = sorted({(p.x, p.y) for p in points})

    def half(seq):
        h = []
        for p in seq:
            while len(h) > 1 and ((h[-1][0] - h[-2][0]) * (p[1] - h[-2][1])
                                  - (h[-1][1] - h[-2][1]) * (p[0] - h[-2][0])) <= 0:
                h.pop()
            h.append(p)
        return h[:-1]

    return [db.Point(x, y) for x, y in half(pts) + half(reversed(pts))]


def reach(db, diffusion, taps, dbu: float):
    """Smallest radius (um) at which the taps cover all of `diffusion`;
    None when even SEARCH_UM does not (no tap at all, for one)."""
    def covered(r):
        return (diffusion - inflate(db, taps, r)).is_empty()

    high = round(SEARCH_UM / dbu)
    if taps.is_empty() or not covered(high):
        return None
    low = 0
    while high - low > 1:
        mid = (low + high) // 2
        low, high = (low, mid) if covered(mid) else (mid, high)
    return round(high * dbu, 3)


def measure(db, layout, top) -> dict:
    """-> per device type: diffusion groups, untapped groups, worst distance."""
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

    ntap, ptap = contacted(nplus & nwell), contacted(pplus - nwell)
    groups = {"pmos": [], "nmos": [((nplus - nwell), ptap)]}
    for well in nwell.each():
        area = db.Region(well)
        diffusion = pplus & area
        if not diffusion.is_empty():
            groups["pmos"].append((diffusion, ntap & area))
    result = {}
    for kind, pairs in groups.items():
        if not pairs or any(d.is_empty() for d, _ in pairs):
            raise ValueError(f"no {kind} diffusion found")
        readings = [reach(db, d, t, layout.dbu) for d, t in pairs]
        found = [r for r in readings if r is not None]
        result[kind] = {"wells": len(pairs), "untapped": len(readings) - len(found),
                        "max_um": max(found) if found else None}
    return result


def passes(reading: dict) -> bool:
    return all(r["untapped"] == 0 and r["max_um"] is not None
               and r["max_um"] <= LIMIT_UM for r in reading.values())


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


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def evaluate(db, def_path: Path, cells: Path) -> dict:
    layout, top = place(db, def_path.read_text(), cells)
    reading = measure(db, layout, top)
    removed = remove_taps(layout, top)
    control = measure(db, layout, top)
    ok = passes(reading) and removed > 0 and not passes(control)
    return {"verdict": "PASS" if ok else "FAIL", "limit_um": LIMIT_UM,
            "def_sha256": sha256(def_path), "cell_gds_sha256": sha256(cells),
            "reading": reading,
            "control": {"tap_instances_removed": removed, "reading": control}}


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--pdk-root", default=str(Path.home() / ".ciel"))
    args = ap.parse_args()
    recorded = json.loads(PAR.read_text())["flow"]
    cells = Path(args.pdk_root) / "gf180mcuC" / CELL_GDS
    for path in (DEF, cells):
        if not path.exists():
            print(f"BLOCKED: no {path}")
            return 2
    import klayout.db as db

    record = evaluate(db, DEF, cells)
    print(json.dumps(record, indent=2))
    if (record["def_sha256"] != recorded["route_artifacts"][DEF.name]
            or record["cell_gds_sha256"] != recorded["physical_inputs"][CELL_GDS]):
        print(f"FAIL: DEF or cell GDS is not what {PAR.name} records")
        return 1
    if args.write:
        EVIDENCE.write_text(json.dumps(record, indent=2) + "\n")
    elif not EVIDENCE.exists() or json.loads(EVIDENCE.read_text()) != record:
        print(f"FAIL: drift against {EVIDENCE.relative_to(REPO)}")
        return 1
    return 0 if record["verdict"] == "PASS" else 1


if __name__ == "__main__":
    sys.exit(main())

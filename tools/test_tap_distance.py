#!/usr/bin/env python3
"""Regression tests for flow/tap_distance.py on a two-device layout.

Needs the pinned venv (klayout.db and `klt tap-distance`), no PDK:
    .venv-fv/bin/python -I -B tools/test_tap_distance.py
"""
import contextlib
import hashlib
import importlib.util
import io
import sys
import tempfile
import unittest
from pathlib import Path

import klayout.db as db

REPO = Path(__file__).resolve().parent.parent
KLT = Path(sys.executable).parent / "klt"
SPEC = importlib.util.spec_from_file_location("tap_distance", REPO / "flow/tap_distance.py")
td = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(td)


def layout_of(ndiff: tuple):
    """An NMOS diffusion at `ndiff` (dbu = nm) with its substrate tap ending
    at the origin, and a tapped PMOS in its own N-well."""
    layout = db.Layout()
    layout.dbu = 0.001
    top = layout.create_cell("top")

    def box(name, *xy):
        top.shapes(layout.layer(*td.LAYERS[name])).insert(db.Box(*xy))

    def device(xy, implant):
        box("comp", *xy)
        box(implant, *xy)

    device((-1000, -1000, 0, 0), "pplus")
    box("contact", -600, -600, -400, -400)
    device(ndiff, "nplus")
    box("nwell", 30000, 0, 40000, 10000)
    device((31000, 1000, 32000, 2000), "nplus")
    box("contact", 31400, 1400, 31600, 1600)
    device((33000, 1000, 34000, 2000), "pplus")
    return layout, top


class TapDistance(unittest.TestCase):
    def measure(self, ndiff):
        layout, top = layout_of(ndiff)
        with tempfile.TemporaryDirectory() as work:
            return td.measure(db, KLT, layout, top, Path(work))

    def test_a_point_just_past_the_limit_fails(self):
        # far corner (2190, 14840): 15.000723 um from the tap
        reading = self.measure((1690, 14340, 2190, 14840))
        self.assertEqual(reading["nmos"]["status"], "fail")
        self.assertGreater(reading["nmos"]["max_um"], td.LIMIT_UM)
        self.assertFalse(td.passes(reading))

    def test_a_near_diffusion_passes_and_its_bound_errs_long(self):
        reading = self.measure((1000, 1000, 2000, 2000))
        self.assertTrue(td.passes(reading), reading)
        self.assertGreaterEqual(reading["nmos"]["max_um"], 2.828)
        self.assertEqual((reading["pmos"]["wells"], reading["pmos"]["untapped"]), (1, 0))
        self.assertEqual(reading["pmos"]["uncovered_um2"], 0)

    def test_pmos_reach_does_not_cross_a_notch_in_its_well(self):
        # two arms of one N-well, joined at the left; the taps are in the
        # lower arm, the PMOS in the upper one, 2 um of substrate between
        layout = db.Layout()
        layout.dbu = 0.001
        top = layout.create_cell("top")

        def box(name, *um):
            top.shapes(layout.layer(*td.LAYERS[name])).insert(
                db.Box(*(v * 1000 for v in um)))

        for well in ((0, 8, 28, 11), (0, 13, 28, 16), (0, 11, 2, 13)):
            box("nwell", *well)
        for x in (8, 26):
            box("comp", x, 9, x + 1, 10)
            box("nplus", x, 9, x + 1, 10)
            box("contact", x + 0.4, 9.4, x + 0.6, 9.6)
        box("comp", 1, 14, 10, 15)
        box("pplus", 1, 14, 10, 15)
        with tempfile.TemporaryDirectory() as work:
            reading = td.measure(db, KLT, layout, top, Path(work))
        self.assertEqual(reading["pmos"]["status"], "pass", reading)
        self.assertGreater(reading["pmos"]["uncovered_um2"], 0.5)
        reading["nmos"]["status"] = "pass"  # the fixture has no NMOS
        self.assertFalse(td.passes(reading))

    def test_the_default_cell_gds_is_where_klt_finds_the_pdk(self):
        with tempfile.TemporaryDirectory() as tmp:
            klt = Path(tmp) / "klt"
            klt.write_text("#!/bin/sh\necho '{\"assets\": {\"libs_ref\": \"/somewhere/gf180mcuC/libs.ref\"}}'\n")
            klt.chmod(0o755)
            self.assertEqual(td.cell_gds(klt, None),
                             Path("/somewhere/gf180mcuC") / td.CELL_GDS)
            self.assertEqual(td.cell_gds(klt, "/chosen"),
                             Path("/chosen/gf180mcuC") / td.CELL_GDS)

    def test_the_hashes_are_of_the_bytes_measured(self):
        with tempfile.TemporaryDirectory() as tmp:
            layout, top = layout_of((1000, 1000, 2000, 2000))
            top.name = "cell__filltie"
            top.shapes(layout.layer(0, 0)).insert(db.Box(0, 0, 40000, 20000))
            cells, placed = Path(tmp) / "cells.gds", Path(tmp) / "x.def"
            layout.write(str(cells))
            text = ("UNITS DISTANCE MICRONS 1000 ;\nCOMPONENTS 1 ;\n"
                    "- t cell__filltie + PLACED ( 0 0 ) N ;\nEND COMPONENTS\n")
            placed.write_text(text)
            original = td.place

            def replace_then_place(*args):
                placed.write_text("replaced after the read")
                return original(*args)

            td.place = replace_then_place
            try:
                record = td.evaluate(db, KLT, placed, cells)
            finally:
                td.place = original
            self.assertEqual(record["def_sha256"],
                             hashlib.sha256(text.encode()).hexdigest())

    def test_a_klt_that_is_not_the_pin_blocks_and_keeps_the_record(self):
        with tempfile.TemporaryDirectory() as tmp:
            stale = Path(tmp) / "klt"
            stale.write_text("#!/bin/sh\n[ \"$1\" = --version ] && "
                             "echo 'klt 0.9.2' && exit 0\n"
                             "printf 'positional arguments:\\n    drc\\n'\n")
            stale.chmod(0o755)
            placed, record = Path(tmp) / "x.def", Path(tmp) / "record.json"
            placed.write_text("unread")
            record.write_text("kept")
            old = td.DEF, td.EVIDENCE
            td.DEF, td.EVIDENCE = placed, record
            try:
                with contextlib.redirect_stdout(io.StringIO()) as out:
                    code = td.run(db, stale, placed, write=True)
            finally:
                td.DEF, td.EVIDENCE = old
            self.assertEqual((code, record.read_text()), (2, "kept"))
            self.assertIn("installed klt is 0.9.2", out.getvalue())


if __name__ == "__main__":
    unittest.main()

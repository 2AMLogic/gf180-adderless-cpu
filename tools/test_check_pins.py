#!/usr/bin/env python3
"""Exit-code contract tests for tools/check_pins.py (issue #56).

Subprocess-driven and hermetic: each case points --repo-root at a
scratch fixture tree (a Makefile, layout/toolchain.json and the two
evidence directories) and runs the real checker on it, so no klt,
simulator, venv or network is involved.  The fixture carries no
layout/toolchain_pin.py: the shared pin check is the checker's own code,
and --repo-root names only the tree whose pin and evidence are checked.

Covers the layout pin rules the checker shares with
layout/toolchain_pin.py -- a FILL marker, a missing field or an empty
command list is a stated failure (PIN_MISMATCH, exit 1); an unreadable,
invalid or non-object pin is could-not-run (exit 2) -- and the two
comparisons that stay the checker's own: klt_install against the
Makefile's FV_PINS, and klt_last_verified_commit against every flow
record's provenance.klt_git_commit.  One run reports every finding.

Run: python3 -I tools/test_check_pins.py
"""

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
CHECK = Path(__file__).resolve().parent / "check_pins.py"
MAKEFILE = 'FV_PINS = "klayout-tools==0.9.2" "cocotb==2.1.0"\n'
PIN_FILE = "layout/toolchain.json"
PIN = {
    "klt_install": "klayout-tools==0.9.2",
    "klt_required_commands": ["drc", "lvs"],
    "klt_last_verified_commit": "c0ffee",
    "klayout_package_min": "0.30",
}
SMOKE_REPORT = {
    "provenance": {"klt_version": "klt 0.9.2"},
    "environment": {"cocotb_version": "2.1.0"},
}
DRC_REPORT = {
    "provenance": {"klt_version": "0.9.2", "klt_git_commit": "c0ffee"},
}


class CheckPinsExitCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="check-pins-"))
        self.write("Makefile", MAKEFILE)
        self.write("verification/evidence/smoke.json",
                   json.dumps(SMOKE_REPORT))
        self.write("flow/evidence/drc.json", json.dumps(DRC_REPORT))
        self.write_pin(PIN)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel, text):
        path = self.tmp / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        return path

    def write_pin(self, doc):
        return self.write(PIN_FILE, json.dumps(doc, indent=2))

    def run_check(self, checker=CHECK):
        """Run the real checker on the fixture from an unrelated cwd; ->
        the CompletedProcess."""
        return subprocess.run(
            [sys.executable, "-I", str(checker), "--repo-root", str(self.tmp)],
            cwd=str(self.tmp.parent), capture_output=True, text=True)

    def run_with_validator(self, source):
        """Give a copy of the checker its own validator, or none if missing."""
        with tempfile.TemporaryDirectory() as root:
            checker = Path(root) / "tools/check_pins.py"
            checker.parent.mkdir()
            shutil.copyfile(CHECK, checker)
            if source is not None:
                validator = Path(root) / "layout/toolchain_pin.py"
                validator.parent.mkdir()
                validator.write_text(source, encoding="utf-8")
            return self.run_check(checker)

    def mismatches(self, p):
        """Assert a stated failure (exit 1, no traceback); -> the
        PIN_MISMATCH lines in the order the checker reported them."""
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertNotIn("Traceback", p.stderr)
        return [line for line in p.stdout.splitlines()
                if line.startswith("PIN_MISMATCH: ")]

    def assert_could_not_run(self, p, message):
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn(f"COULD_NOT_RUN: {message}", p.stdout)
        self.assertNotIn("Traceback", p.stderr)

    def test_matching_tree_passes(self):
        p = self.run_check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("checked 2 evidence report(s): PASS", p.stdout)

    def test_validator_loaded_once_per_check(self):
        source = (REPO / "layout/toolchain_pin.py").read_text(encoding="utf-8")
        p = self.run_with_validator(source + '\nprint("validator loaded")\n')
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertEqual(p.stdout.splitlines().count("validator loaded"), 1)

    def test_validator_load_failure_is_could_not_run(self):
        for source in (None, "def broken(", 'raise ImportError("broken")'):
            with self.subTest(source=source):
                self.assert_could_not_run(
                    self.run_with_validator(source),
                    "cannot load layout/toolchain_pin.py: ")

    def commit_tree(self, version, commit="0123456789ab" + "c" * 28):
        spec = f"klayout-tools @ git+https://example.org/klt@{commit}"
        self.write("Makefile", f'FV_PINS = "{spec}" "cocotb==2.1.0"\n')
        self.write_pin(dict(PIN, klt_install=spec, klt_last_verified_commit=commit))
        self.write("verification/evidence/smoke.json", json.dumps(
            dict(SMOKE_REPORT, provenance={"klt_version": f"klt {version}"})))
        self.write("flow/evidence/drc.json", json.dumps(
            {"provenance": {"klt_version": version, "klt_git_commit": commit}}))
        return spec

    def test_commit_pin_matching_tree_passes(self):
        self.commit_tree("0.10.15.dev589+g0123456789ab")
        p = self.run_check()
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)

    def test_evidence_off_the_commit_pin_is_fail(self):
        # another commit, a release number and a dirty build of the commit
        for version in ("0.10.15.dev589+gffffffffffff", "0.10.15",
                        "0.10.15.dev589+g0123456789ab.d20261229"):
            with self.subTest(version=version):
                spec = self.commit_tree(version)
                lines = self.mismatches(self.run_check())
                self.assertEqual(len(lines), 2, lines)
                for line in lines:
                    self.assertIn(f"records klt {version}, but FV_PINS pins {spec}", line)

    def test_fill_marker_is_fail(self):
        self.write_pin(dict(PIN, klt_install="FILL"))
        self.assertEqual(self.mismatches(self.run_check()), [
            "PIN_MISMATCH: layout/toolchain.json: klt_install still carries "
            "a FILL marker",
            "PIN_MISMATCH: layout/toolchain.json: klt_install is 'FILL', "
            'but FV_PINS pins "klayout-tools==0.9.2"; the layout pin and '
            "the Makefile pin must move together",
        ])

    def test_missing_field_is_fail(self):
        pin = dict(PIN)
        del pin["klayout_package_min"]
        self.write_pin(pin)
        self.assertEqual(self.mismatches(self.run_check()), [
            "PIN_MISMATCH: layout/toolchain.json: klayout_package_min is "
            "missing or not a string"])

    def test_empty_command_list_is_fail(self):
        self.write_pin(dict(PIN, klt_required_commands=[]))
        self.assertEqual(self.mismatches(self.run_check()), [
            "PIN_MISMATCH: layout/toolchain.json: klt_required_commands "
            "must be a non-empty list of command names"])

    def test_invalid_json_is_could_not_run(self):
        self.write(PIN_FILE, "{")
        self.assert_could_not_run(
            self.run_check(), "cannot read layout/toolchain.json: ")

    def test_missing_pin_file_is_could_not_run(self):
        (self.tmp / PIN_FILE).unlink()
        self.assert_could_not_run(
            self.run_check(), "cannot read layout/toolchain.json: ")

    def test_non_object_pin_is_could_not_run(self):
        self.write(PIN_FILE, "[]")
        self.assert_could_not_run(
            self.run_check(), "layout/toolchain.json is not a JSON object")

    def test_install_version_off_the_makefile_pin_is_fail(self):
        self.write_pin(dict(PIN, klt_install="klayout-tools==0.9.1"))
        self.assertEqual(self.mismatches(self.run_check()), [
            "PIN_MISMATCH: layout/toolchain.json: klt_install is "
            "'klayout-tools==0.9.1', but FV_PINS pins "
            '"klayout-tools==0.9.2"; the layout pin and the Makefile pin '
            "must move together"])

    def test_evidence_commit_off_the_pin_is_fail(self):
        self.write_pin(dict(PIN, klt_last_verified_commit="deadbeef"))
        self.assertEqual(self.mismatches(self.run_check()), [
            "PIN_MISMATCH: flow/evidence/drc.json: "
            "provenance.klt_git_commit is c0ffee, but layout/toolchain.json "
            "klt_last_verified_commit is 'deadbeef'; the flow evidence was "
            "not produced by the pinned commit"])

    def test_every_finding_is_reported_in_one_run(self):
        self.write_pin({
            "klt_install": "klayout-tools==0.9.1",
            "klt_required_commands": [],
            "klt_last_verified_commit": "deadbeef",
            "klayout_package_min": "FILL",
        })
        self.assertEqual(self.mismatches(self.run_check()), [
            "PIN_MISMATCH: layout/toolchain.json: klayout_package_min "
            "still carries a FILL marker",
            "PIN_MISMATCH: layout/toolchain.json: klt_required_commands "
            "must be a non-empty list of command names",
            "PIN_MISMATCH: layout/toolchain.json: klt_install is "
            "'klayout-tools==0.9.1', but FV_PINS pins "
            '"klayout-tools==0.9.2"; the layout pin and the Makefile pin '
            "must move together",
            "PIN_MISMATCH: flow/evidence/drc.json: "
            "provenance.klt_git_commit is c0ffee, but layout/toolchain.json "
            "klt_last_verified_commit is 'deadbeef'; the flow evidence was "
            "not produced by the pinned commit",
        ])


if __name__ == "__main__":
    unittest.main()

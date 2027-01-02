#!/usr/bin/env python3
"""Exit-code contract and write-guard tests for tools/agreement.py
(issue #68).

Subprocess-driven and hermetic, like tools/test_smoke_exits.py: a fake
venv whose bin/klt prints a canned report, simulator binaries stubbed on
PATH.  The fake klt can also copy the committed RTL trace files into the
run's ADDERLESS_TRACE_DIR, which stands in for a cocotb run that produced
traces; the simulator's files are always regenerated for real from the
manifest (standard library only). The cleanup test calls main twice in
one process to check that a failed start cannot delete kept traces.

Covers the tiers the live lane cannot hit on a healthy toolchain: klt
emitting no JSON (BLOCKED, 2), a run that produced no trace pair or
compared no row (BLOCKED, 2, in check and in control mode: never a pass,
whatever the named tests' messages), a mutant whose named tests fail for
another reason or carry no comparator message, null included
(CONTROL_DEFECT, 1), and the write guards: a BLOCKED control run leaves
the committed control record byte-identical, and only a passing `--write`
that is not a control run installs the trace files.

Run: python3 -I tools/test_agreement_exits.py
"""

import contextlib
import io
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))

from test_smoke_exits import (  # noqa: E402
    TREE_DIRS, fake_venv, sim_stubs, stub_env)

RUNNER = REPO / "tools" / "agreement.py"
EVIDENCE = REPO / "verification" / "evidence"
TRACES = REPO / "verification" / "agreement" / "traces"
CONTROL_REL = Path("verification") / "evidence" / "agreement-control.json"
REPORT_REL = Path("verification") / "evidence" / "agreement.json"


def canned(name):
    """A committed klt report without its provenance (the runner adds
    its own)."""
    report = json.loads((EVIDENCE / name).read_text(encoding="utf-8"))
    report.pop("provenance", None)
    return report


def write_klt(klt: Path, payload, copy_traces: bool) -> None:
    """A fake klt: `--version` prints the pinned version; a run prints
    the canned report (payload None -> prints nothing) and, when asked,
    copies the committed RTL traces into ADDERLESS_TRACE_DIR."""
    if payload is None:
        body = "exit 0"
    else:
        (klt.parent / "report.json").write_text(json.dumps(payload),
                                                encoding="utf-8")
        body = 'cat "$(dirname "$0")/report.json"'
    if copy_traces:
        body = (f'cp "{TRACES}"/*.rtl.json "$ADDERLESS_TRACE_DIR"/ && ' + body)
    klt.write_text('#!/bin/sh\n'
                   'case "$1" in --version) printf \'klt 0.10.15.dev589+g1d6a1014936f\\n\'; exit 0;; esac\n'
                   f"{body}\n")
    klt.chmod(0o755)


class AgreementExitCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agreement-exits-"))
        self.klt = fake_venv(self.tmp)
        self.simbin = sim_stubs(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_agreement(self, payload, copy_traces, *flags, cwd=REPO):
        write_klt(self.klt, payload, copy_traces)
        return subprocess.run(
            [sys.executable, str(RUNNER), "--venv", str(self.tmp / "venv"),
             *flags], capture_output=True, text=True, cwd=str(cwd),
            env=stub_env(self.simbin))

    def check(self, proc, code, *words):
        self.assertEqual(proc.returncode, code, proc.stdout + proc.stderr)
        for word in words:
            self.assertIn(word, proc.stdout + proc.stderr)

    def test_no_json_is_blocked_in_both_modes(self):
        self.check(self.run_agreement(None, False), 2, "BLOCKED")
        self.check(self.run_agreement(None, False, "--control"), 2, "BLOCKED")

    def test_check_mode_without_traces_compares_nothing(self):
        self.check(self.run_agreement(canned("agreement.json"), False),
                   2, "BLOCKED", "nothing was compared")

    def test_check_mode_with_traces_passes(self):
        self.check(self.run_agreement(canned("agreement.json"), True), 0, "PASS")

    def test_failed_start_preserves_kept_traces(self):
        write_klt(self.klt, canned("agreement.json"), True)
        with mock.patch.object(sys, "path", sys.path.copy()), \
                mock.patch.object(tempfile, "tempdir", str(self.tmp)), \
                mock.patch.dict(os.environ, stub_env(self.simbin)), \
                contextlib.redirect_stdout(io.StringIO()) as out:
            main = runpy.run_path(str(RUNNER))["main"]
            os.environ["FV_KEEP"] = "1"
            self.assertEqual(main(["--venv", str(self.tmp / "venv")]), 0,
                             out.getvalue())
            kept, = self.tmp.glob("agreement-traces-*")
            files = {p.name for p in kept.glob("*.json")}
            self.assertEqual(files, {p.name for p in TRACES.glob("*.json")})

            del os.environ["FV_KEEP"]
            self.assertEqual(main(["--venv", str(self.tmp / "absent")]), 2)
            self.assertIn("NOT_RUN", out.getvalue())
            self.assertEqual(list(self.tmp.glob("agreement-traces-*")), [kept])
            self.assertEqual({p.name for p in kept.glob("*.json")}, files)

    def test_control_with_no_tests_is_blocked(self):
        self.check(self.run_agreement({"status": "pass", "tests": []}, True,
                                      "--control"), 2, "CONTROL_BLOCKED")

    def test_control_without_traces_is_blocked(self):
        # the named tests fail on comparator reports, but nothing was compared
        self.check(self.run_agreement(canned("agreement-control.json"), False,
                                      "--control"), 2, "CONTROL_BLOCKED")

    def test_control_failing_for_another_reason_is_a_defect(self):
        report = canned("agreement-control.json")
        for test in report["tests"]:
            if test["status"] == "failed":
                test["error_message"] = "TypeError: boom"
        self.check(self.run_agreement(report, True, "--control"),
                   1, "CONTROL_DEFECT", "another reason")

    def test_control_passing_named_tests_is_a_defect(self):
        report = canned("agreement-control.json")
        report["tests"] = [t for t in report["tests"] if t["status"] == "passed"]
        report["status"] = "pass"
        self.check(self.run_agreement(report, True, "--control"),
                   1, "CONTROL_DEFECT", "absent")

    def test_control_with_a_null_message_is_a_defect(self):
        # a null message is no comparator report, and must not crash
        report = canned("agreement-control.json")
        for test in report["tests"]:
            if test["status"] == "failed":
                test["error_message"] = None
        self.check(self.run_agreement(report, True, "--control"),
                   1, "CONTROL_DEFECT", "another reason")

    def test_control_without_traces_is_blocked_whatever_the_message(self):
        # nothing compared blocks before the named tests are checked
        report = canned("agreement-control.json")
        for test in report["tests"]:
            if test["status"] == "failed":
                test["error_message"] = "TypeError: boom"
        proc = self.run_agreement(report, False, "--control")
        self.check(proc, 2, "CONTROL_BLOCKED", "no trace row was compared")
        self.assertNotIn("another reason", proc.stdout + proc.stderr)

    def test_control_on_comparator_reports_is_ok(self):
        self.check(self.run_agreement(canned("agreement-control.json"), True,
                                      "--control"), 0, "CONTROL_OK")


class ControlWriteGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="agreement-control-"))
        ignore = shutil.ignore_patterns("build", ".klt", "__pycache__")
        for d in TREE_DIRS + ("asm", "sim"):
            shutil.copytree(REPO / d, self.tmp / d, ignore=ignore)
        self.record = self.tmp / CONTROL_REL
        self.klt = fake_venv(self.tmp)
        self.simbin = sim_stubs(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_write(self, payload, copy_traces, *flags):
        write_klt(self.klt, payload, copy_traces)
        return subprocess.run(
            [sys.executable, "tools/agreement.py", "--venv",
             str(self.tmp / "venv"), *flags, "--write"],
            cwd=str(self.tmp), capture_output=True, text=True,
            env=stub_env(self.simbin))

    def run_control_write(self, payload, copy_traces):
        before = self.record.read_bytes()
        proc = self.run_write(payload, copy_traces, "--control")
        return proc, before, self.record.read_bytes()

    def drop_a_trace(self):
        """Delete one committed trace file of the tree copy; -> its path
        and the bytes a run that installs the traces must put back."""
        path = sorted((self.tmp / TRACES.relative_to(REPO)).glob("*.json"))[0]
        content = path.read_bytes()
        path.unlink()
        return path, content

    def test_blocked_run_keeps_committed_record(self):
        p, before, after = self.run_control_write(
            canned("agreement-control.json"), False)
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertEqual(after, before, "a BLOCKED control run overwrote "
                         "the committed control record")
        self.assertIn("CONTROL_BLOCKED", p.stdout)
        self.assertIn("not written", p.stdout)

    def test_passing_control_is_rewritten(self):
        report = canned("agreement-control.json")
        report["tests"] = report["tests"][:-1]       # visibly different
        p, before, after = self.run_control_write(report, True)
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("CONTROL_OK", p.stdout)
        self.assertNotEqual(after, before, "a passing control run did not "
                         "rewrite the committed control record")

    def test_a_passing_write_installs_the_traces(self):
        trace, content = self.drop_a_trace()
        p = self.run_write(canned("agreement.json"), True)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn(f"WROTE {trace.parent.resolve()}", p.stdout)
        self.assertEqual(trace.read_bytes(), content)

    def test_a_control_write_does_not_install_the_traces(self):
        trace, _ = self.drop_a_trace()
        p = self.run_write(canned("agreement-control.json"), True, "--control")
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertIn("CONTROL_OK", p.stdout)
        self.assertFalse(trace.exists(), "a control run installed traces")

    def test_a_failing_write_does_not_install_the_traces(self):
        trace, _ = self.drop_a_trace()
        report = canned("agreement.json")
        report["status"] = "fail"
        p = self.run_write(report, True)
        self.assertEqual(p.returncode, 1, p.stdout + p.stderr)
        self.assertFalse(trace.exists(), "a failing run installed traces")


if __name__ == "__main__":
    unittest.main()

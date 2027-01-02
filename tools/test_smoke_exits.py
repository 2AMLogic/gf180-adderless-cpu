#!/usr/bin/env python3
"""Exit-code, write-guard and control request tests for tools/smoke.py
(issues #7, #11 and #147).

Subprocess-driven and hermetic: each case points --venv at a scratch
fake venv whose bin/klt prints a canned stdout, so no real klt,
cocotb or iverilog run is involved (simulator binaries are stubbed
on PATH, so no host toolchain is needed either).  Covers the tiers
the live smoke lane cannot hit on a healthy toolchain: klt emitting no JSON
(BLOCKED, exit 2, in check and --control mode), and a --control run
whose report carries no tests (BLOCKED, 2) versus a mutant that
passes (FAIL, 1) or fails everything (PASS, 0).

The write-guard cases (issue #11) run `--control --write` in a
throwaway copy of rtl/tools/verification: recorded results are
append-only evidence, so the committed negative-control record
(verification/evidence/smoke-control.json) may be replaced only when
the control verdict is OK -- every smoke test failed under the
mutant, and at least one ran.  A run that executed no tests
(CONTROL_BLOCKED) or whose mutant did not fail (CONTROL_DEFECT) is
not a control record, so the committed file must be left
byte-identical.

The shared-process cases (issue #139) cover the runner's four entry
points together: tools/smoke.py, tools/cpu.py, tools/agreement.py and
tools/random_agreement.py each hand the runner their own settings, so
importing them into one process, in any order, must leave tools/smoke.py
as it was and every entry point running exactly what it runs alone.

Run: python3 tools/test_smoke_exits.py
"""

import itertools
import json
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
TOOLS = Path(__file__).resolve().parent
SMOKE = TOOLS / "smoke.py"
TREE_DIRS = ("rtl", "tools", "verification")
CONTROL_REL = Path("verification") / "evidence" / "smoke-control.json"

# The runner's entry points: name -> (the cocotb module of its request,
# the define of its mutant, its extra flags, and its --control verdict on
# a report whose one test, "smoke", failed).  The four verdicts differ
# because each entry point judges the report its own way.
ENTRY_POINTS = {
    "smoke": ("test_smoke", "SMOKE_MUTATE", (),
              (0, "CONTROL_OK mutant fails the smoke test")),
    "cpu": ("test_cpu", "ADDERLESS_MUTATE", (),
            (1, "CONTROL_DEFECT mutant did NOT fail: "
                "{'dr0005_taken_jz_table': None")),
    "agreement": ("test_agreement", "ADDERLESS_MUTATE", (),
                  (2, "CONTROL_BLOCKED no trace row was compared")),
    "random_agreement": ("test_random_programs", "ADDERLESS_MUTATE",
                         ("--seeds", "0"),
                         (2, "CONTROL_BLOCKED incomplete comparison: "
                             "{0: 'no test ran'}")),
}
WRAPPERS = tuple(name for name in ENTRY_POINTS if name != "smoke")
RUNS = [[name, *mode, *ENTRY_POINTS[name][2]]
        for name in ENTRY_POINTS for mode in ((), ("--control",))]

# One interpreter: import the wrappers named on the command line in that
# order, then run every entry point (stdin: RUNS) and print, as JSON, which
# names of tools/smoke.py the imports changed and what each run did.
SHARED_PROCESS = r'''
import contextlib
import importlib
import importlib.util
import io
import json
import sys
from pathlib import Path

tools, venv, log, order = (Path(sys.argv[1]), sys.argv[2], Path(sys.argv[3]),
                           sys.argv[4:])
sys.path.insert(0, str(tools))
sys.path.insert(0, str(tools.parent / "verification"))
import smoke


def load(name):
    if name != "agreement":
        return importlib.import_module(name)
    # By file: on this path the name is the verification/agreement package.
    spec = importlib.util.spec_from_file_location("agreement_cli",
                                                  tools / "agreement.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


before = dict(vars(smoke))
entry = {"smoke": smoke}
for name in order:
    entry[name] = load(name)
after = vars(smoke)
out = {"smoke_changed": sorted(
           name for name in before.keys() | after.keys()
           if name not in before or name not in after
           or before[name] is not after[name]),
       "runs": {}}
for name, *flags in json.load(sys.stdin):
    log.write_text("")
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = entry[name].main(["--venv", venv, *flags])
    out["runs"][" ".join([name, *flags])] = [code, stdout.getvalue(),
                                             log.read_text()]
print(json.dumps(out))
'''


def fake_venv(root: Path) -> Path:
    """A venv-shaped dir under root whose bin/python imports cocotb
    "successfully" (exit 0); -> the bin/klt path (its payload is
    written by write_klt)."""
    venv = root / "venv"
    (venv / "bin").mkdir(parents=True)
    py = venv / "bin" / "python"
    py.write_text("#!/bin/sh\nexit 0\n")
    py.chmod(0o755)
    return venv / "bin" / "klt"


def write_klt(klt: Path, payload) -> None:
    """Fake klt printing the canned JSON report (payload None ->
    prints nothing).  printf is a shell builtin: no PATH lookup, so the
    fake klt stays hermetic even with an empty ambient PATH."""
    if payload is None:
        body = "exit 0"
    else:
        body = f"printf '%s\\n' {shlex.quote(payload)}"
    klt.write_text(f"#!/bin/sh\n{body}\n")
    klt.chmod(0o755)


def sim_stubs(root: Path) -> Path:
    """Stub iverilog/vvp in a scratch dir (never run, but tooling()
    requires them on PATH -- CI's fast lane has no toolchain);
    -> that dir, to prepend to PATH."""
    simbin = root / "simbin"
    simbin.mkdir()
    for b in ("iverilog", "vvp"):
        stub = simbin / b
        stub.write_text("#!/bin/sh\nexit 0\n")
        stub.chmod(0o755)
    return simbin


def stub_env(simbin: Path) -> dict:
    env = dict(os.environ)
    env["PATH"] = os.pathsep.join(
        (str(simbin), env.get("PATH", "")))
    return env


class SmokeExitCodeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="smoke-exits-"))
        self.klt = fake_venv(self.tmp)
        self.simbin = sim_stubs(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_smoke(self, payload, *flags):
        """Write the fake klt (payload None -> prints nothing), then run
        smoke.py against it; -> the CompletedProcess."""
        write_klt(self.klt, payload)
        return subprocess.run(
            [sys.executable, str(SMOKE), "--venv", str(self.tmp / "venv"),
             *flags], capture_output=True, text=True,
            env=stub_env(self.simbin))

    def test_no_json_check_mode_is_blocked(self):
        p = self.run_smoke(None)
        self.assertEqual(p.returncode, 2)
        self.assertIn("BLOCKED", p.stderr)

    def test_no_json_control_mode_is_blocked(self):
        p = self.run_smoke(None, "--control")
        self.assertEqual(p.returncode, 2)
        self.assertIn("BLOCKED", p.stderr)

    def test_control_no_tests_is_blocked(self):
        report = json.dumps({"status": "pass", "tests": []})
        p = self.run_smoke(report, "--control")
        self.assertEqual(p.returncode, 2)
        self.assertIn("CONTROL_BLOCKED", p.stdout)

    def test_control_mutant_passes_is_fail(self):
        report = json.dumps({"status": "pass",
                             "tests": [{"name": "smoke", "status":
                                        "passed"}]})
        p = self.run_smoke(report, "--control")
        self.assertEqual(p.returncode, 1)
        self.assertIn("CONTROL_DEFECT", p.stdout)

    def test_control_mutant_fails_all_is_pass(self):
        report = json.dumps({"status": "fail",
                             "tests": [{"name": "smoke", "status":
                                        "failed"}]})
        p = self.run_smoke(report, "--control")
        self.assertEqual(p.returncode, 0)
        self.assertIn("CONTROL_OK", p.stdout)

    def test_control_request_paths_with_symlinked_tmpdir(self):
        # Record the request handed to klt, then stop without a report.
        self.klt.write_text('#!/bin/sh\n'
                            'printf "%s\\n" "$2" > "$TMPDIR/request-path"\n')
        self.klt.chmod(0o755)
        real = self.tmp.resolve() / "one" / "two" / "real"
        real.mkdir(parents=True)
        link = self.tmp / "link"
        link.symlink_to(real, target_is_directory=True)
        for tmpdir in (real, link):
            for suite in ("smoke", "cpu", "agreement", "random"):
                with self.subTest(tmpdir=tmpdir, suite=suite):
                    self.check_control_request(suite, tmpdir)

    def check_control_request(self, suite, tmpdir):
        env = stub_env(self.simbin)
        env.update(TMPDIR=str(tmpdir), FV_KEEP="1")
        runner = "random_agreement" if suite == "random" else suite
        p = subprocess.run(
            [sys.executable, str(REPO / "tools" / f"{runner}.py"),
             "--venv", str(self.tmp / "venv"), "--control"],
            capture_output=True, text=True, env=env)
        self.assertEqual(p.returncode, 2, p.stdout + p.stderr)
        self.assertIn("klt produced no JSON report", p.stderr)

        captured = tmpdir / "request-path"
        path = Path(captured.read_text().strip()).resolve()
        captured.unlink()
        self.assertIn(tmpdir.resolve(), path.parents)
        req = json.loads(path.read_text())
        evidence = REPO / "verification" / "evidence"
        orig = json.loads((evidence / f"{suite}-request.json").read_text())
        sources = [(path.parent / s).resolve() for s in req["sources"]]
        self.assertEqual(sources, [(evidence / s).resolve()
                                   for s in orig["sources"]])
        self.assertEqual(
            (path.parent / req["testbench"]["search_path"]).resolve(),
            (evidence / orig["testbench"]["search_path"]).resolve())
        if suite == "smoke":
            rtl, define = "smoke_reg.v", "SMOKE_MUTATE"
        else:
            rtl, define = "adderless_core.v", "ADDERLESS_MUTATE"
        mutant = req["sources"][sources.index(REPO / "rtl" / rtl)]
        self.assertEqual(req["options"]["source_defines"],
                         {mutant: {define: None}})


class SharedProcessTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="smoke-shared-"))
        self.klt = fake_venv(self.tmp)
        self.simbin = sim_stubs(self.tmp)
        self.log = self.tmp / "requests.log"
        # A fake klt that logs the lines of its request naming the cocotb
        # module and the mutant define (shell builtins only), then reports
        # one failed test.
        report = json.dumps({"status": "fail", "tests": [
            {"name": "smoke", "status": "failed"}]})
        self.klt.write_text(
            "#!/bin/sh\n"
            "case \"$1\" in --version) printf 'klt fake\\n'; exit 0;; esac\n"
            "while IFS= read -r line; do\n"
            "  case \"$line\" in *'\"module\"'*|*_MUTATE*)"
            f" printf '%s\\n' \"$line\" >> {shlex.quote(str(self.log))};;"
            " esac\n"
            "done < \"$2\"\n"
            f"printf '%s\\n' {shlex.quote(report)}\n")
        self.klt.chmod(0o755)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def alone(self):
        """{run: [exit code, stdout, the fake klt's log]} with every run
        in a process of its own, as the make targets start them."""
        out = {}
        for name, *flags in RUNS:
            self.log.write_text("")
            proc = subprocess.run(
                [sys.executable, "-B", str(TOOLS / f"{name}.py"), "--venv",
                 str(self.tmp / "venv"), *flags], capture_output=True,
                text=True, env=stub_env(self.simbin))
            self.assertEqual(proc.stderr, "", name)
            out[" ".join([name, *flags])] = [proc.returncode, proc.stdout,
                                             self.log.read_text()]
        return out

    def together(self, order):
        """The same runs from one process that imported ``order``."""
        proc = subprocess.run(
            [sys.executable, "-I", "-B", "-c", SHARED_PROCESS, str(TOOLS),
             str(self.tmp / "venv"), str(self.log), *order],
            input=json.dumps(RUNS), capture_output=True, text=True,
            env=stub_env(self.simbin))
        self.assertEqual(proc.returncode, 0, proc.stderr)
        return json.loads(proc.stdout)

    def test_each_entry_point_runs_its_own_request_and_verdict(self):
        alone = self.alone()
        for name, (module, define, flags, control) in ENTRY_POINTS.items():
            check = " ".join([name, *flags])
            code, stdout, log = alone[" ".join([name, "--control", *flags])]
            self.assertEqual(code, control[0], stdout)
            self.assertIn(control[1], stdout)
            # the committed request, then its mutant copy
            self.assertEqual(alone[check][2].split(),
                             ['"module":', f'"{module}",'])
            self.assertEqual(log.split(), ['"module":', f'"{module}",',
                                           f'"{define}":', 'null'])

    def test_importing_the_entry_points_together_changes_none(self):
        alone = self.alone()
        for order in itertools.permutations(WRAPPERS):
            got = self.together(order)
            self.assertEqual(got["smoke_changed"], [], order)
            self.assertEqual(got["runs"], alone, order)


class ControlWriteGuardTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp(prefix="smoke-control-"))
        for d in TREE_DIRS:
            shutil.copytree(REPO / d, self.tmp / d,
                            ignore=shutil.ignore_patterns("build", ".klt"))
        self.record = self.tmp / CONTROL_REL
        self.klt = fake_venv(self.tmp)
        self.simbin = sim_stubs(self.tmp)

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def run_control_write(self, report):
        """Run smoke.py --control --write in the tree copy against the
        fake klt; -> (CompletedProcess, bytes-before, bytes-after)."""
        write_klt(self.klt, json.dumps(report))
        before = self.record.read_bytes()
        proc = subprocess.run(
            [sys.executable, "tools/smoke.py", "--venv",
             str(self.tmp / "venv"), "--control", "--write"],
            cwd=str(self.tmp), capture_output=True, text=True,
            env=stub_env(self.simbin))
        return proc, before, self.record.read_bytes()

    def test_blocked_run_keeps_committed_record(self):
        p, before, after = self.run_control_write(
            {"status": "pass", "tests": []})
        self.assertEqual(p.returncode, 2, p.stdout)
        self.assertEqual(after, before,
                         "a no-tests (BLOCKED) control run overwrote the "
                         "committed control record")
        self.assertIn("CONTROL_BLOCKED", p.stdout)
        self.assertIn("not written", p.stdout)

    def test_defect_run_keeps_committed_record(self):
        p, before, after = self.run_control_write(
            {"status": "pass",
             "tests": [{"name": "smoke_reg_follows_d",
                        "status": "passed"}]})
        self.assertEqual(p.returncode, 1, p.stdout)
        self.assertEqual(after, before,
                         "a mutant-did-not-fail (DEFECT) control run "
                         "overwrote the committed control record")
        self.assertIn("CONTROL_DEFECT", p.stdout)
        self.assertIn("not written", p.stdout)

    def test_passing_control_is_rewritten(self):
        p, before, after = self.run_control_write(
            {"status": "fail",
             "tests": [{"name": "smoke_reg_follows_d",
                        "status": "failed"}]})
        self.assertEqual(p.returncode, 0, p.stdout)
        self.assertIn("CONTROL_OK", p.stdout)
        self.assertNotIn("not written", p.stdout)
        self.assertNotEqual(after, before,
                            "a passing control run did not rewrite the "
                            "committed control record")
        recorded = json.loads(after)
        self.assertEqual(recorded.get("status"), "fail")
        self.assertEqual([t["status"] for t in recorded.get("tests", [])],
                         ["failed"])


if __name__ == "__main__":
    unittest.main()

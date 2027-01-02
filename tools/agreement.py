#!/usr/bin/env python3
"""Agreement-suite evidence (issue #68): the assembler, the simulator and
the CPU RTL agree on every cycle of every program.

The same runner as tools/smoke.py -- same modes, statuses, exit codes,
compare and evidence-write guards -- pointed at the agreement request.
One cold-start command does everything: tools/agreement.py assembles
every program of verification/agreement/suite.json, runs the simulator
on each (verification/agreement/suite.py), runs cocotb through klt
(verification/test_agreement.py runs each program on the RTL and compares
the traces live), then checks the trace files: the fresh RTL files must
agree with the fresh simulator files, and both must reproduce the
committed ones under verification/agreement/traces/.

  --write     re-run and (re)write verification/evidence/agreement.json
              and the committed trace files
  --control   run the ADDERLESS_MUTATE core (taken conditional branch one
              cycle short): every program with a taken conditional branch
              must fail on a comparator report that names the cycle

The smoke control requires every test to fail.  That cannot hold here:
most programs never take a conditional branch.  Instead the named tests
in MUST_FAIL have to fail with the comparator's own report in their
message, so a control cannot pass on an unrelated breakage.  A run that
compared no trace row is BLOCKED, never a pass, in either mode.
"""

import os
import shutil
import sys
import tempfile
from functools import partial
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "verification"))

import smoke  # noqa: E402
from agreement import suite, traces  # noqa: E402
from agreement.control import MUST_FAIL, missed_named_tests  # noqa: E402

COMMITTED = suite.TRACES
LOADED = suite.Suite()


def _read_runs(directory, program, side):
    path = traces.path(directory, program, side)
    return traces.read(path)["runs"] if path.exists() else []


def run_klt(directory, klt, request, outdir, env):
    """Run klt with ADDERLESS_TRACE_DIR set, then write the simulator's
    trace files beside the RTL's from the same manifest."""
    env["ADDERLESS_TRACE_DIR"] = str(directory)
    report = smoke.run_klt(klt, request, outdir, env)
    if report is not None:
        for program in LOADED.programs.values():
            traces.write(directory, program.name, "sim",
                         traces.sim_records(program))
    return report


def compare(directory, committed, fresh, current_hashes):
    """smoke.compare, plus the trace files: each fresh file must reproduce
    its committed one, and the fresh simulator and RTL traces must agree."""
    status, reasons = smoke.compare(committed, fresh, current_hashes)
    if status == "STALE":
        return status, reasons
    tstatus, treasons, _ = traces.verify(directory, COMMITTED,
                                         list(LOADED.programs))
    if tstatus != "PASS":
        return tstatus, reasons + treasons
    return status, reasons


def control_verdict(directory: Path, report: dict) -> tuple:
    tests = {t["name"]: t for t in report.get("tests", [])}
    if not tests:
        return "BLOCKED", (f"no tests ran; report status "
                           f"{report.get('status')}")
    rows = sum(traces.compared_rows(run) for program in LOADED.programs
               for run in _read_runs(directory, program, "rtl"))
    if not rows:
        return "BLOCKED", "no trace row was compared"
    missed = missed_named_tests(tests, repr)
    if missed:
        return "FAIL", f"mutant did NOT fail on a trace mismatch: {missed}"
    failed = sum(t["status"] == "failed" for t in tests.values())
    return "PASS", (f"mutant fails {failed} of {len(tests)} tests; each of "
                    f"{len(MUST_FAIL)} named tests on a comparator report")


def settings(directory):
    """Bind the runner steps to this invocation's trace directory."""
    return smoke.Settings(
        request=smoke.EVID / "agreement-request.json",
        report=smoke.EVID / "agreement.json",
        control=smoke.EVID / "agreement-control.json",
        rtl=("rtl/adderless_core.v", "rtl/adderless_cpu.v"),
        mutant_source_suffix="rtl/adderless_core.v",
        mutant_define={"ADDERLESS_MUTATE": None},
        claim=(
            "the assembler, the simulator and the CPU RTL agree cycle for cycle "
            "on every program of verification/agreement/suite.json under "
            "Icarus, and the committed traces reproduce; zero-delay RTL only: "
            "no routed timing, no synthesis or mapped-netlist adder check"),
        control_claim=(
            "negative control: the ADDERLESS_MUTATE core (taken conditional "
            "branch one cycle short) fails every agreement program that takes a "
            "conditional branch, each on a comparator report naming the cycle"),
        run_klt=partial(run_klt, directory),
        compare=partial(compare, directory),
        control_verdict=partial(control_verdict, directory))


def _install(directory):
    """Make the fresh trace files the committed ones; drop files of
    programs that are no longer in the suite."""
    COMMITTED.mkdir(parents=True, exist_ok=True)
    expected = set()
    for name in LOADED.programs:
        for side in traces.SIDES:
            source = traces.path(directory, name, side)
            shutil.copy(source, traces.path(COMMITTED, name, side))
            expected.add(source.name)
    for stale in COMMITTED.glob("*.json"):
        if stale.name not in expected:
            stale.unlink()


def main(argv=None) -> int:
    args = smoke.parser(__doc__).parse_args(argv)
    directory = Path(tempfile.mkdtemp(prefix="agreement-traces-"))
    try:
        code = smoke.run(settings(directory), args)
        if code == 0 and args.write and not args.control:
            # The live comparison passed; the files must agree too before
            # they become the committed evidence.
            status, reasons, _ = traces.verify(directory, directory,
                                               list(LOADED.programs))
            if status != "PASS":
                print(status + ": " + "; ".join(reasons))
                return smoke.EXIT[status]
            _install(directory)
            print(f"WROTE {COMMITTED}")
        return code
    finally:
        if not os.environ.get("FV_KEEP"):
            shutil.rmtree(directory, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

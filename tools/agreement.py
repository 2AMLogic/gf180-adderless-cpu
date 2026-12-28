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
import re
import shutil
import sys
import tempfile
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "verification"))

import smoke  # noqa: E402
from agreement import suite, traces  # noqa: E402

smoke.REQUEST = smoke.EVID / "agreement-request.json"
smoke.REPORT = smoke.EVID / "agreement.json"
smoke.CONTROL = smoke.EVID / "agreement-control.json"
smoke.RTL_ALL = ["rtl/adderless_core.v", "rtl/adderless_cpu.v"]
smoke.MUTANT_SOURCE_SUFFIX = "rtl/adderless_core.v"
smoke.MUTANT_DEFINE = {"ADDERLESS_MUTATE": None}
smoke.CLAIM = (
    "the assembler, the simulator and the CPU RTL agree cycle for cycle "
    "on every program of verification/agreement/suite.json under Icarus, "
    "and the committed traces reproduce; zero-delay RTL only: no routed "
    "timing, no synthesis or mapped-netlist adder check")
smoke.CONTROL_CLAIM = (
    "negative control: the ADDERLESS_MUTATE core (taken conditional branch "
    "one cycle short) fails every agreement program that takes a "
    "conditional branch, each on a comparator report naming the cycle")

# Every program with a taken conditional branch, and the comparator's own
# controls (they start from traces that agree).
MUST_FAIL = ("agree_taken_jz", "agree_control_flow", "agree_helper_ret",
             "agree_cmp_branch_irq", "agree_reserved_operand",
             "agree_wrap_fetch", "comparator_rejects_altered_traces")
# What a comparator report looks like (agreement.compare): the cycle, and
# the field or the row shift.
REPORT = re.compile(r"cycle \d+(, field [\w\[\]]+|: the RTL trace)")

COMMITTED = suite.TRACES
LOADED = suite.Suite()
_fresh = {}          # this run's trace directory and the rows it compared


def _read_runs(directory, program, side):
    path = traces.path(directory, program, side)
    return traces.read(path)["runs"] if path.exists() else []


_run_klt = smoke.run_klt


def run_klt(klt, request, outdir, env):
    """Run klt with ADDERLESS_TRACE_DIR set, then write the simulator's
    trace files beside the RTL's from the same manifest."""
    directory = Path(tempfile.mkdtemp(prefix="agreement-traces-"))
    env["ADDERLESS_TRACE_DIR"] = str(directory)
    report = _run_klt(klt, request, outdir, env)
    if report is not None:
        for program in LOADED.programs.values():
            traces.write(directory, program.name, "sim",
                         traces.sim_records(program))
        _fresh["dir"] = directory
        _fresh["rows"] = sum(
            traces.compared_rows(run) for program in LOADED.programs
            for run in _read_runs(directory, program, "rtl"))
    else:
        shutil.rmtree(directory, ignore_errors=True)
    return report


_compare = smoke.compare


def compare(committed, fresh, current_hashes):
    """smoke.compare, plus the trace files: each fresh file must reproduce
    its committed one, and the fresh simulator and RTL traces must agree."""
    status, reasons = _compare(committed, fresh, current_hashes)
    if status == "STALE" or "dir" not in _fresh:
        return status, reasons
    tstatus, treasons, _ = traces.verify(_fresh["dir"], COMMITTED,
                                         list(LOADED.programs))
    if tstatus != "PASS":
        return tstatus, reasons + treasons
    return status, reasons


def missed_named_tests(tests: dict, excerpt=str) -> dict:
    """The MUST_FAIL tests that did not fail on a comparator report,
    keyed by name with the reason: absent, another status, or "failed
    for another reason: <excerpt>".  `tests` are keyed by name.  A
    missing or null message is an empty string, for the match and for
    the excerpt alike.  `excerpt` formats the first 120 characters of
    the message (flow/flow_cpu.py's mapped control shares this check
    and keeps the excerpt plain; the RTL control quotes it)."""
    missed = {}
    for name in MUST_FAIL:
        test = tests.get(name)
        if test is None:
            missed[name] = "absent"
            continue
        message = test.get("error_message") or ""
        if test["status"] != "failed":
            missed[name] = test["status"]
        elif not REPORT.search(message):
            missed[name] = (f"failed for another reason: "
                            f"{excerpt(message[:120])}")
    return missed


def control_verdict(report: dict) -> tuple:
    tests = {t["name"]: t for t in report.get("tests", [])}
    if not tests:
        return "BLOCKED", (f"no tests ran; report status "
                           f"{report.get('status')}")
    if not _fresh.get("rows"):
        return "BLOCKED", "no trace row was compared"
    missed = missed_named_tests(tests, repr)
    if missed:
        return "FAIL", f"mutant did NOT fail on a trace mismatch: {missed}"
    failed = sum(t["status"] == "failed" for t in tests.values())
    return "PASS", (f"mutant fails {failed} of {len(tests)} tests; each of "
                    f"{len(MUST_FAIL)} named tests on a comparator report")


smoke.run_klt = run_klt
smoke.compare = compare
smoke.control_verdict = control_verdict


def _install():
    """Make the fresh trace files the committed ones; drop files of
    programs that are no longer in the suite."""
    COMMITTED.mkdir(parents=True, exist_ok=True)
    expected = set()
    for name in LOADED.programs:
        for side in traces.SIDES:
            source = traces.path(_fresh["dir"], name, side)
            shutil.copy(source, traces.path(COMMITTED, name, side))
            expected.add(source.name)
    for stale in COMMITTED.glob("*.json"):
        if stale.name not in expected:
            stale.unlink()


def main() -> int:
    args = sys.argv[1:]
    code = smoke.main()
    try:
        if code == 0 and "--write" in args and "--control" not in args:
            # The live comparison passed; the files must agree too before
            # they become the committed evidence.
            status, reasons, _ = traces.verify(_fresh["dir"], _fresh["dir"],
                                               list(LOADED.programs))
            if status != "PASS":
                print(status + ": " + "; ".join(reasons))
                return smoke.EXIT[status]
            _install()
            print(f"WROTE {COMMITTED}")
    finally:
        if not os.environ.get("FV_KEEP") and "dir" in _fresh:
            shutil.rmtree(_fresh["dir"], ignore_errors=True)
    return code


if __name__ == "__main__":
    smoke.__doc__ = __doc__
    sys.exit(main())

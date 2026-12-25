#!/usr/bin/env python3
"""CPU verification evidence for rtl/adderless_*.v (issue #66).

The same runner as tools/smoke.py -- same modes, statuses, exit codes,
compare and evidence-write guards -- pointed at the CPU request, RTL and
records.  `--write` records verification/evidence/cpu.json; `--control`
runs the ADDERLESS_MUTATE core (taken conditional branch one cycle short)
and requires the suite to fail on the branch cycle tables.

The smoke control requires every test to fail.  That cannot hold here: most
CPU tests never take a conditional branch.  Instead the named tests in
MUST_FAIL have to fail, so a control cannot pass on an unrelated breakage
that leaves them green.
"""

import sys

import smoke

MUST_FAIL = ("dr0005_taken_jz_table", "dr0005_conditional_branch_tables")

smoke.REQUEST = smoke.EVID / "cpu-request.json"
smoke.REPORT = smoke.EVID / "cpu.json"
smoke.CONTROL = smoke.EVID / "cpu-control.json"
smoke.RTL_ALL = ["rtl/adderless_core.v", "rtl/adderless_cpu.v"]
smoke.MUTANT_SOURCE_SUFFIX = "rtl/adderless_core.v"
smoke.MUTANT_DEFINE = {"ADDERLESS_MUTATE": None}
smoke.CLAIM = (
    "the CPU RTL passes the directed tests of verification/test_cpu.py "
    "under Icarus: zero-delay RTL only; no simulator agreement, no routed "
    "timing, no synthesis or mapped-netlist adder check")
smoke.CONTROL_CLAIM = (
    "negative control: the ADDERLESS_MUTATE core (taken conditional branch "
    "one cycle short) fails the same suite the committed report passes")


def control_verdict(report: dict) -> tuple:
    tests = {t["name"]: t["status"] for t in report.get("tests", [])}
    if not tests:
        return "BLOCKED", (f"no tests ran; report status "
                           f"{report.get('status')}")
    missed = {n: tests.get(n) for n in MUST_FAIL if tests.get(n) != "failed"}
    if missed:
        return "FAIL", f"mutant did NOT fail: {missed}"
    failed = sum(s == "failed" for s in tests.values())
    return "PASS", f"mutant fails {failed} of {len(tests)} tests"


smoke.control_verdict = control_verdict

if __name__ == "__main__":
    smoke.__doc__ = __doc__
    sys.exit(smoke.main())

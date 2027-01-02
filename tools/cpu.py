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


SETTINGS = smoke.Settings(
    request=smoke.EVID / "cpu-request.json",
    report=smoke.EVID / "cpu.json",
    control=smoke.EVID / "cpu-control.json",
    rtl=("rtl/adderless_core.v", "rtl/adderless_cpu.v"),
    mutant_source_suffix="rtl/adderless_core.v",
    mutant_define={"ADDERLESS_MUTATE": None},
    claim=(
        "the CPU RTL passes the directed tests of verification/test_cpu.py "
        "under Icarus: zero-delay RTL only; no simulator agreement, no "
        "routed timing, no synthesis or mapped-netlist adder check"),
    control_claim=(
        "negative control: the ADDERLESS_MUTATE core (taken conditional "
        "branch one cycle short) fails the same suite the committed report "
        "passes"),
    control_verdict=control_verdict)


def main(argv=None) -> int:
    return smoke.run(SETTINGS, smoke.parser(__doc__).parse_args(argv))


if __name__ == "__main__":
    sys.exit(main())

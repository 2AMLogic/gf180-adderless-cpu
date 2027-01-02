#!/usr/bin/env python3
"""Random-program agreement evidence (issue #104): seeded random programs
run on the simulator and on the CPU RTL agree on every field of every cycle.

The same runner as tools/smoke.py -- same statuses, exit codes and compare
guards -- pointed at the random-program request.  verification/agreement/
randprog.py makes a program and input schedule from each seed;
verification/test_random_programs.py compares one seed per cocotb test.

  (default)   re-run every recorded seed and require
              verification/evidence/random.json and
              verification/agreement/random_coverage.md to reproduce
  --write     re-run and (re)write both; only when every seed agrees and
              the coverage table has every required item
  --control   run the ADDERLESS_MUTATE core (taken conditional branch one
              cycle short): every seed that takes a conditional branch must
              fail on a comparator report naming the cycle, every other
              seed must pass; with --write, records random-control.json
  --seeds S   only these seeds ("0-19", "7").  Recorded seeds are checked
              against their entries in the committed record; a seed outside
              it is just run and compared.  Not with --write.

A seed counts only with its own evidence: a run (or record) is BLOCKED
unless every selected seed has its test and compared rows -- all of them
when the test passed.  A partial run writes nothing.
"""

import argparse
import json
import os
import re
import shutil
import sys
import tempfile
from functools import partial
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "verification"))

import smoke  # noqa: E402
from agreement import coverage, randprog, suite  # noqa: E402

ALL_SEEDS = list(range(200))
# The committed record of all the seeds, and its coverage table.
RECORD = smoke.EVID / "random.json"
CONTROL = smoke.EVID / "random-control.json"
TABLE = REPO / "verification" / "agreement" / "random_coverage.md"
TITLE = f"Coverage of the {len(ALL_SEEDS)} random programs"

# What a comparator report looks like (agreement.compare).
REPORT = re.compile(r"cycle \d+(, field [\w\[\]]+|: the RTL trace)")


def test_name(seed):
    return f"random_seed_{seed:04d}"


def evidence_gaps(seeds, report):
    """{seed: why} for every selected seed without its own evidence: its
    test ran, rows were compared, and a passing test compared them all."""
    tests = {t["name"]: t for t in report.get("tests", [])}
    programs = report["provenance"]["random"]["programs"]
    gaps = {}
    for seed in seeds:
        test = tests.get(test_name(seed))
        compared = programs.get(str(seed), {}).get("rows", 0)
        if test is None or test["status"] == "skipped":
            gaps[seed] = "no test ran"
        elif not compared:
            gaps[seed] = "no trace row was compared"
        elif (test["status"] == "passed"
                and compared != randprog.generate(seed).cycles):
            gaps[seed] = f"only {compared} rows were compared"
    return gaps


def run_klt(seeds, programs, klt, request, outdir, env):
    """Run klt on the selected seeds and collect what each one compared."""
    directory = Path(tempfile.mkdtemp(prefix="random-agreement-"))
    try:
        env["ADDERLESS_SEEDS"] = ",".join(map(str, seeds))
        env["ADDERLESS_RANDOM_DIR"] = str(directory)
        report = smoke.run_klt(klt, request, outdir, env)
        for seed in seeds:
            path = directory / f"seed_{seed}.json"
            if path.exists():
                programs[str(seed)] = json.loads(path.read_text())
    finally:
        shutil.rmtree(directory, ignore_errors=True)
    if report is not None:
        for test in report.get("tests", []):
            if test.get("status") == "failed":
                print(f"{test['name']}: {test.get('error_message')}")
    return report


def provenance(programs, settings, klt, defines, claim):
    """smoke.provenance plus the seeds, their programs and the row count."""
    out = smoke.provenance(settings, klt, defines, claim)
    out["random"] = {
        "cycle_limit": randprog.CYCLE_LIMIT,
        "seed_count": len(programs),
        "rows_compared": sum(p["rows"] for p in programs.values()),
        "programs": programs,
    }
    return out


def restrict(report, seeds):
    """The committed report cut down to ``seeds``, so a subset run can be
    compared with it."""
    out = json.loads(json.dumps(report))
    names = {test_name(s) for s in seeds}
    out["tests"] = [t for t in out.get("tests", []) if t["name"] in names]
    out["test_count"] = len(out["tests"])
    for key, status in (("passed_count", "passed"),
                        ("failed_count", "failed"),
                        ("skipped_count", "skipped")):
        out[key] = sum(t["status"] == status for t in out["tests"])
    block = out["provenance"]["random"]
    block["programs"] = {str(s): block["programs"][str(s)] for s in seeds
                         if str(s) in block["programs"]}
    block["seed_count"] = len(block["programs"])
    block["rows_compared"] = sum(p["rows"] for p in block["programs"].values())
    return out


def compare(seeds, committed, fresh, current_hashes):
    """smoke.compare on the recorded seeds of the selection.  Every selected
    seed, recorded or not, must pass with its own evidence."""
    if committed["provenance"].get("rtl_sha256") != current_hashes:
        return smoke.compare(committed, fresh, current_hashes)     # STALE
    gaps = evidence_gaps(seeds, fresh)
    if gaps:
        status = "FAIL" if fresh.get("status") == "fail" else "BLOCKED"
        return status, [f"incomplete comparison: {gaps}"]
    if fresh.get("status") != "pass":
        return smoke.compare(committed, fresh, current_hashes)
    if seeds != ALL_SEEDS:
        recorded = [s for s in seeds if s in ALL_SEEDS]
        committed = restrict(committed, recorded)
        fresh = restrict(fresh, recorded)
    return smoke.compare(committed, fresh, current_hashes)


def taken_branches(seed):
    """Taken conditional branches in the simulator's trace of ``seed``."""
    seen = coverage.Coverage()
    seen.add(suite.simulate(randprog.generate(seed)).rows)
    return sum(seen.branches[name, True] for name in coverage.CONDITIONS)


def control_verdict(seeds, report):
    tests = {t["name"]: t for t in report.get("tests", [])}
    if not tests:
        return "BLOCKED", (f"no tests ran; report status "
                           f"{report.get('status')}")
    gaps = evidence_gaps(seeds, report)
    wrong, failed = {}, 0
    for seed in seeds:
        test = tests.get(test_name(seed))
        must_fail = taken_branches(seed) > 0
        if test is None:
            wrong[seed] = "absent"
        elif test["status"] != ("failed" if must_fail else "passed"):
            wrong[seed] = test["status"]
        elif must_fail:
            failed += 1
            message = test.get("error_message") or ""
            if not REPORT.search(message):
                wrong[seed] = f"failed for another reason: {message[:120]!r}"
    # A wrong verdict on a seed that compared rows is a defect; a seed that
    # compared none is a broken run.
    programs = report["provenance"]["random"]["programs"]
    defects = {s: why for s, why in wrong.items()
               if programs.get(str(s), {}).get("rows")}
    if defects:
        return "FAIL", f"mutant did NOT fail on a trace mismatch: {defects}"
    if gaps:
        return "BLOCKED", f"incomplete comparison: {gaps}"
    if not failed:
        return "BLOCKED", "no selected seed takes a conditional branch"
    return "PASS", (f"mutant fails {failed} of {len(tests)} seeds, each on a "
                    f"comparator report")


def coverage_of(seeds):
    """Coverage of the executed simulator traces.  The passing run compared
    every row of them with the RTL's."""
    seen = coverage.Coverage()
    for seed in seeds:
        seen.add(suite.simulate(randprog.generate(seed)).rows)
    return seen


def settings(seeds):
    """Only this invocation's klt and provenance steps share the program rows."""
    programs = {}
    return smoke.Settings(
        request=smoke.EVID / "random-request.json",
        report=RECORD,
        control=CONTROL,
        rtl=("rtl/adderless_core.v", "rtl/adderless_cpu.v"),
        mutant_source_suffix="rtl/adderless_core.v",
        mutant_define={"ADDERLESS_MUTATE": None},
        claim=(
            "the simulator and the CPU RTL agree on every field of every cycle "
            "of each seeded random program (verification/agreement/randprog.py) "
            "under Icarus; zero-delay RTL only: no routed timing, no mapped "
            "netlist"),
        control_claim=(
            "negative control: the ADDERLESS_MUTATE core (taken conditional "
            "branch one cycle short) fails every random program that takes a "
            "conditional branch, each on a comparator report naming the cycle"),
        run_klt=partial(run_klt, seeds, programs),
        provenance=partial(provenance, programs),
        compare=partial(compare, seeds),
        control_verdict=partial(control_verdict, seeds))


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--control", action="store_true")
    ap.add_argument("--seeds", type=randprog.parse_seeds)
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    args = ap.parse_args(argv)
    if args.seeds is not None and args.write:
        ap.error("--write records all seeds; do not pass --seeds")
    seeds = ALL_SEEDS if args.seeds is None else args.seeds
    # With no recorded seed there is nothing to check against.
    adhoc = not set(seeds) & set(ALL_SEEDS)

    scratch = Path(tempfile.mkdtemp(prefix="random-record-"))
    try:
        # A record is installed only after its coverage passes, and a seed
        # outside the record is only run: both are written to a scratch
        # report.  Every other run is against the committed record.
        to_scratch = not args.control and (args.write or adhoc)
        report = scratch / RECORD.name if to_scratch else RECORD
        code = smoke.run(
            settings(seeds),
            argparse.Namespace(venv=args.venv, control=args.control,
                               write=args.write or to_scratch),
            report=report)
        if code or args.control:
            return code
        if to_scratch:
            # smoke's write mode only looks at klt's status.
            gaps = evidence_gaps(seeds, json.loads(
                report.read_text(encoding="utf-8")))
            if gaps:
                print(f"BLOCKED: incomplete comparison, nothing recorded: "
                      f"{gaps}")
                return smoke.EXIT["BLOCKED"]
        if seeds != ALL_SEEDS:
            return code
        seen = coverage_of(ALL_SEEDS)
        missing = seen.missing()
        if missing:
            print("FAIL: coverage does not reach " + ", ".join(missing))
            return smoke.EXIT["FAIL"]
        table = seen.table(TITLE)
        if args.write:
            shutil.copy(report, RECORD)
            TABLE.write_text(table, encoding="utf-8")
            print(f"WROTE {RECORD} and {TABLE}")
        elif not TABLE.exists() or TABLE.read_text(encoding="utf-8") != table:
            print(f"FAIL: {TABLE} does not reproduce")
            return smoke.EXIT["FAIL"]
        return code
    finally:
        if not os.environ.get("FV_KEEP"):
            shutil.rmtree(scratch, ignore_errors=True)


if __name__ == "__main__":
    sys.exit(main())

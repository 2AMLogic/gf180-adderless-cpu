"""Trace files of the agreement suite: one per program and side.

``traces/<program>.sim.json`` is what the simulator produced and
``traces/<program>.rtl.json`` what the RTL produced for every run of that
program; both hold the rows in ``sim/README.md``'s trace format:

    {"program": "taken_jz", "runs": [
        {"case": "", "image_sha256": "...", "outcome": "agree",
         "rows": [{"cycle": 1, "a": 0, ...}, ...]}]}

``case`` names the run inside a family (which reserved byte, where).
``outcome`` is ``agree``, or ``unwritten_read`` for a program both sides
must refuse; such a run also carries ``refused``, the cycle at which the
side refused, and ``error``, its message.  Its rows stop before that
cycle on the RTL side (the refusal precedes the closing edge) and include
it on the simulator's (the simulator records the row, then refuses).

``tools/agreement.py`` regenerates the simulator files, takes the RTL
files from the cocotb run, and checks both against the committed ones
(``verify``).  Standard library only.
"""

import json
from pathlib import Path

from . import compare, suite

SIDES = ("sim", "rtl")
RUN_KEYS = {"case", "image_sha256", "outcome", "rows"}
REFUSAL_KEYS = {"refused", "error"}
OUTCOMES = ("agree", "unwritten_read")


def path(directory, program, side):
    if side not in SIDES:
        raise ValueError(f"side must be one of {SIDES}, not {side!r}")
    return Path(directory) / f"{program}.{side}.json"


def record(run, image, outcome, rows, refusal=None):
    """The file's entry for one run.  ``refusal`` is (cycle, message)
    when the outcome is a refusal."""
    entry = {"case": run.case,
             "image_sha256": suite.image_sha256(image),
             "outcome": outcome,
             "rows": rows}
    if outcome != "agree":
        entry["refused"], entry["error"] = refusal
    return entry


def dump(program, runs):
    """The file's text: valid JSON with one compact row per line, so a
    diff shows the cycle that changed."""
    out = ["{", f' "program": {json.dumps(program)}, "runs": [']
    for i, run in enumerate(runs):
        head = {k: v for k, v in run.items() if k != "rows"}
        out.append("  " + json.dumps(head)[:-1] + ', "rows": [')
        rows = [json.dumps(row, separators=(",", ":")) for row in run["rows"]]
        if rows:
            out.append(",\n".join("   " + row for row in rows))
        out.append("  ]}")
        out[-1] += "," if i < len(runs) - 1 else ""
    out += [" ]", "}", ""]
    return "\n".join(out)


def write(directory, program, side, runs):
    """Write one trace file; ``runs`` is a list of record() entries."""
    target = path(directory, program, side)
    target.parent.mkdir(parents=True, exist_ok=True)
    tmp = target.with_name(target.name + ".tmp")
    tmp.write_text(dump(program, runs), encoding="utf-8")
    tmp.replace(target)


def read(path):
    """Read one trace file -> {"program": name, "runs": [...]}, checking
    its shape (the rows themselves are checked by compare._schema)."""
    document = json.loads(Path(path).read_text(encoding="utf-8"))
    if (not isinstance(document, dict)
            or set(document) != {"program", "runs"}
            or not isinstance(document["program"], str)
            or not isinstance(document["runs"], list)):
        raise ValueError(f"{path}: not a trace file")
    for i, run in enumerate(document["runs"]):
        if (not isinstance(run, dict)
                or run.get("outcome") not in OUTCOMES):
            raise ValueError(f"{path}: run {i + 1} is not a run record")
        wanted = RUN_KEYS | (REFUSAL_KEYS if run["outcome"] != "agree" else set())
        if set(run) != wanted:
            raise ValueError(f"{path}: run {i + 1} has keys {sorted(run)}")
    return document


def sim_records(program):
    """The simulator's records for every run of a program."""
    records = []
    for run in program.runs:
        result = suite.simulate(run)
        if result.error is None:
            records.append(record(run, run.image(), "agree", result.rows))
        else:
            records.append(record(
                run, run.image(), "unwritten_read", result.rows,
                (result.refused, str(result.error))))
    return records


def compared_rows(entry):
    return len(entry["rows"]) if entry["outcome"] == "agree" else 0


def between(sim_entry, rtl_entry, what):
    """Compare one run's two records.  -> (Verdict | None, problem | None):
    a Verdict for an ``agree`` run, otherwise a problem string or None."""
    if sim_entry["outcome"] != rtl_entry["outcome"]:
        return None, (f"{what}: the simulator's outcome is "
                      f"{sim_entry['outcome']!r}, the RTL's "
                      f"{rtl_entry['outcome']!r}")
    if sim_entry["outcome"] != "agree":
        if sim_entry["refused"] != rtl_entry["refused"]:
            return None, (f"{what}: the simulator refused at cycle "
                          f"{sim_entry['refused']}, the RTL at "
                          f"{rtl_entry['refused']}")
        return None, None
    return compare.compare(sim_entry["rows"], rtl_entry["rows"], what), None


def _reproduce(committed, fresh, what):
    """Does a fresh file reproduce the committed one?  -> [reasons]."""
    problems = []
    if committed["program"] != fresh["program"]:
        problems.append(f"{what}: names program {fresh['program']!r}")
    if len(committed["runs"]) != len(fresh["runs"]):
        problems.append(f"{what}: {len(fresh['runs'])} run(s), the "
                        f"committed file {len(committed['runs'])}")
        return problems
    for i, (old, new) in enumerate(zip(committed["runs"], fresh["runs"])):
        run = f"{what} run {i + 1} ({new['case'] or 'the only one'})"
        for key in ("case", "image_sha256", "outcome", "refused", "error"):
            if old.get(key) != new.get(key):
                problems.append(f"{run}: {key} is {new.get(key)!r}, the "
                                f"committed file {old.get(key)!r}")
        if old["outcome"] != "agree":
            if len(old["rows"]) != len(new["rows"]):
                problems.append(f"{run}: {len(new['rows'])} row(s) before the "
                                f"refusal, the committed file {len(old['rows'])}")
            continue
        verdict = compare.compare(old["rows"], new["rows"], run)
        if not verdict.ok:
            problems.append(verdict.reason)
    return problems


def verify(fresh_dir, committed_dir, names):
    """Check a fresh set of trace files against the committed ones.

    Every program must have both files on both sides, each fresh file
    must reproduce its committed file, and the fresh simulator and RTL
    traces must agree run by run.  -> (status, reasons, rows compared)
    with status PASS, FAIL, NOT_RUN or BLOCKED: NOT_RUN when a committed
    file is missing, BLOCKED when nothing was compared.
    """
    reasons, rows = [], 0
    missing = [name for name in names
               if not all(path(committed_dir, name, s).exists()
                          for s in SIDES)]
    if missing:
        return "NOT_RUN", [f"no committed trace for {', '.join(missing)}"], 0
    produced = [name for name in names
                if all(path(fresh_dir, name, s).exists() for s in SIDES)]
    if not produced:
        return "BLOCKED", ["the run produced no pair of trace files; "
                           "nothing was compared"], 0
    for name in names:
        label = f"traces/{name}"
        if name not in produced:
            absent = [f"{name}.{s}.json" for s in SIDES
                      if not path(fresh_dir, name, s).exists()]
            reasons.append(f"{label}: the run did not produce "
                           f"{', '.join(absent)}")
            continue
        fresh = {s: read(path(fresh_dir, name, s)) for s in SIDES}
        for side in SIDES:
            committed = read(path(committed_dir, name, side))
            reasons += _reproduce(committed, fresh[side],
                                  f"{label}.{side}.json")
        pairs = min(len(fresh["sim"]["runs"]), len(fresh["rtl"]["runs"]))
        for i in range(pairs):
            s, r = fresh["sim"]["runs"][i], fresh["rtl"]["runs"][i]
            verdict, problem = between(
                s, r, f"{label} run {i + 1} ({r['case'] or 'the only one'})")
            if problem:
                reasons.append(problem)
            elif verdict is not None and not verdict.ok:
                reasons.append(verdict.reason)
        rows += sum(compared_rows(r) for r in fresh["rtl"]["runs"])
    if rows == 0:
        return "BLOCKED", reasons + ["no trace row was compared"], 0
    return ("FAIL" if reasons else "PASS"), reasons, rows

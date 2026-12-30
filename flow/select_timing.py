"""Icarus cell-delay simulation for the DR-0003 select windows."""
from collections import Counter
import re
import subprocess

BENCH_CASES = 8 + 8 * 8
READ_WINDOWS = 8 + 2 * 8 * 8
DELAY_MODES = ("min", "max")

# Icarus cannot elaborate the PDK's paired edge-sensitive ifnone paths for
# combinational cells. OpenSTA emits the two path delays without edge
# qualifiers. Use one supported fallback path and bracket both delays.
FALLBACK_PAIR = re.compile(
    r"ifnone\s+// comb arc posedge [^\n]+\s+"
    r"\(posedge (\w+) => \((\w+):\1\)\) = (\([^\n]+\));"
    r"\s+ifnone\s+// comb arc negedge [^\n]+\s+"
    r"\(negedge \1 => \(\2:\1\)\) = \3;"
)
# Icarus ignores SDF COND arcs, and an SDF arc without a condition does not
# reach a conditional specify path. Each pin pair therefore gets exactly one
# unconditional path in the models and one delay envelope in the SDF.
CONDITIONAL_PATH = re.compile(
    r"\bif\s*\([^\n]*\)\s*(?://[^\n]*\s*)*\([^;]*;")
SPECIFY = re.compile(r"(?ms)^\s*specify\b.*?^\s*endspecify")
MODULE = re.compile(r"(?ms)^module (\w+)\s*\(.*?^endmodule")
MODEL_PATH = re.compile(
    r"(?m)^\s*(?:if\s*\(([^\n]+)\)\s*|ifnone\s*)?"
    r"\(\s*(?:(?:pos|neg)edge\s+)?(\w+)\s*=>\s*\(?\s*(\w+)")
# One delay covers both edges; an empty one, (), marks an edge the arc cannot
# produce.
DELAY = r"(\((?:[\d.-]+::[\d.-]+)?\))"
IOPATH = rf"\(IOPATH (\w+) (\w+) {DELAY}(?: {DELAY})?\)"
SDF_ARC = re.compile(
    rf"(?m)^    (?:\(COND (?P<condition>[^\n]+)\n     )?{IOPATH}(?(condition)\))\n")
SDF_CELL = re.compile(
    r'(?ms)^ \(CELL\n  \(CELLTYPE "(\w+)"\)\n  \(INSTANCE (\S+)\)\n.*?^ \)\n')
ROOT_WIRES = re.compile(
    r'(?m)^ \(CELL\n  \(CELLTYPE "adderless_core"\)\n  \(INSTANCE\)\n'
    r'  \(DELAY\n   \(ABSOLUTE\n((?:    \(INTERCONNECT [^\n]+\)\n)+)'
    r'   \)\n  \)\n \)\n'
)
ZERO_WIRE = re.compile(r"    \(INTERCONNECT \S+ \S+(?: \(0\.0+::0\.0+\))+\)")
RESULT = re.compile(
    r"(?m)^SELECT_TIMING_RESULT cases=(\d+) windows=(\d+) violations=(\d+)$"
)


def model_paths(text):
    """Count each specify path, including conditions and repeated pin pairs.

    OpenROAD emits separate IOPATHs for paired input edges without naming
    the edge, so multiplicity matters even for identical (pin, pin, COND).
    """
    arcs = {}
    for module in MODULE.finditer(text):
        paths = Counter()
        for block in SPECIFY.findall(module[0]):
            plain = re.sub(r"//[^\n]*", "", block)
            entries = MODEL_PATH.findall(plain)
            conditions = sum(bool(condition) for condition, _, _ in entries)
            if (len(entries) != plain.count("=>") or "*>" in plain
                    or conditions != len(re.findall(r"\bif\s*\(", plain))):
                raise ValueError(f"unsupported specify path in {module[1]}")
            for condition, source, target in entries:
                paths[source, target, "".join(condition.split())] += 1
        if paths:
            arcs[module[1]] = paths
    return arcs


def unconditional_models(text):
    """Return compatible models and the arc inventory of the original PDK."""
    arcs = model_paths(text)
    text, pairs = FALLBACK_PAIR.subn(r"ifnone (\1 => \2) = \3;", text)

    def plain(block):
        return re.sub(r"\bifnone\b", "", CONDITIONAL_PATH.sub("", block[0]))

    text = SPECIFY.sub(plain, text)
    compatible = model_paths(text)
    for cell, paths in arcs.items():
        expected = Counter({(src, dst, ""): 1 for src, dst, _ in paths})
        if compatible.get(cell) != expected:
            raise ValueError(f"expected one unconditional model path per pin pair in {cell}")
    return text, arcs, pairs


# The delay and slew tables each Liberty timing type must carry.  Clear and
# preset move the output one way only; the rest of CONSTRAINTS are checks,
# not delays.
RISE = ("cell_rise", "rise_transition")
FALL = ("cell_fall", "fall_transition")
DELAY_TABLES = {"combinational": RISE + FALL, "rising_edge": RISE + FALL,
                "falling_edge": RISE + FALL, "combinational_rise": RISE,
                "combinational_fall": FALL, "preset": RISE, "clear": FALL}
CONSTRAINTS = re.compile(
    r"(non_seq_)?(setup|hold)_(rising|falling)|(recovery|removal)_"
    r"(rising|falling)|min_pulse_width|minimum_period")
LIBERTY_TOKEN = re.compile(
    r"(?P<group>\w+)\s*\((?P<args>[^(){};]*)\)\s*\{|(?P<close>\})"
    r'|\b(?P<attr>timing_type|related_pin)\s*:\s*"?(?P<value>[^";]+)"?\s*;')


def check_characterization(liberty, cells):
    """Require every delay arc of the cells to carry each table of the
    transitions it can produce.  OpenROAD writes an absent table as an
    empty or zero SDF delay, which the SDF alone cannot tell from a real
    one-sided arc."""
    stack, seen = [], set()
    for token in LIBERTY_TOKEN.finditer(re.sub(r"(?s)/\*.*?\*/", "", liberty)):
        if token["group"]:
            name = token["args"].strip().strip('"')
            stack.append((token["group"], name, {}, set()))
            if token["group"] == "cell":
                seen.add(name)
        elif token["attr"]:
            if stack:
                stack[-1][2][token["attr"]] = token["value"].strip()
        elif stack:
            group, _, attrs, tables = stack.pop()
            if stack:
                stack[-1][3].add(group)
            cell = next((n for g, n, _, _ in stack if g == "cell"), None)
            if group != "timing" or cell not in cells:
                continue
            kind = attrs.get("timing_type", "combinational")
            if CONSTRAINTS.fullmatch(kind):
                continue
            where = (f"{cell} {attrs.get('related_pin')} -> "
                     f"{stack[-1][1]} ({kind})")
            if kind not in DELAY_TABLES:
                raise ValueError(f"unsupported Liberty timing type: {where}")
            missing = [t for t in DELAY_TABLES[kind] if t not in tables]
            if missing:
                raise ValueError("missing Liberty delay table "
                                 f"{', '.join(missing)}: {where}")
    if cells - seen:
        raise ValueError(f"cells absent from Liberty: {sorted(cells - seen)}")


def mapped_instances(netlist, arcs, lib):
    """Only the constant tie cells may be absent from the SDF."""
    from check_no_adder import CheckError, Parser

    try:
        top = Parser(netlist).modules()["adderless_core"]
    except (CheckError, KeyError) as exc:
        raise ValueError(f"cannot read mapped adderless_core: {exc}") from exc
    instances = {}
    for cell, name, _ in top.instances:
        if name in instances:
            raise ValueError(f"duplicate mapped instance {name}")
        paths = arcs.get(cell, Counter())
        if not paths and cell not in (f"{lib}__tieh", f"{lib}__tiel"):
            raise ValueError(f"no model paths for {name} ({cell})")
        instances[name] = (cell, paths)
    return instances


def delay_envelope(delays):
    """OpenROAD's two values are not necessarily in ascending order."""
    values = [float(v) for delay in delays if delay != "()"
              for v in delay[1:-1].split("::")]
    if not values:
        return "()"
    return f"({min(values):.5f}::{max(values):.5f})"


def cell_only_sdf(sdf, instances):
    """Strip zero-delay wires and give every cell pin pair one delay envelope,
    after matching raw IOPATHs to the mapped instances' original model paths."""
    root = ROOT_WIRES.search(sdf)
    if not root or not all(ZERO_WIRE.fullmatch(line)
                           for line in root[1].splitlines()):
        raise ValueError("expected zero-delay SDF interconnect for the core")
    sdf = sdf[:root.start()] + sdf[root.end():]
    if "(INTERCONNECT" in sdf:
        raise ValueError("expected cell-only SDF after stripping zero-delay wires")
    return cell_delay_envelopes(sdf, instances)


def cell_delay_envelopes(sdf, instances):
    """Match and normalize cell paths after the caller handles the root wires."""
    merged = 0
    remaining = instances.copy()

    def envelope(cell):
        nonlocal merged
        kind, name = cell.groups()
        expected = remaining.pop(name, None)
        if expected is None or expected[0] != kind:
            raise ValueError(f"unexpected or repeated SDF instance {name} ({kind})")
        _, required = expected
        annotated = Counter()
        found = {}
        for arc in SDF_ARC.finditer(cell[0]):
            condition, source, target, rise, fall = arc.groups()
            fall = fall or rise
            if rise == fall == "()":
                raise ValueError(f"missing SDF delay for {name} ({kind}) {source} -> {target}")
            annotated[source, target, "".join((condition or "").split())] += 1
            found.setdefault((source, target), []).append((rise, fall))
        for label, diff in (("missing", required - annotated),
                            ("unexpected", annotated - required)):
            if diff:
                source, target, condition = next(iter(diff))
                detail = f" if {condition}" if condition else ""
                raise ValueError(f"{label} SDF arc for {name} ({kind}): "
                                 f"{source} -> {target}{detail}")
        lines = []
        for (source, target), values in found.items():
            merged += len(values) - 1
            delays = " ".join(map(delay_envelope, zip(*values)))
            lines.append(f"    (IOPATH {source} {target} {delays})\n")
        body = cell[0]
        first = SDF_ARC.search(body)
        if first:
            body = (body[:first.start()] + "".join(lines)
                    + SDF_ARC.sub("", body[first.start():]))
        if body.count("(IOPATH") != len(found) or \
                re.search(r"\(COND [^\n]*\n\s*\(IOPATH", body):
            raise ValueError(f"unsupported SDF delay entry in {name} ({kind})")
        return body

    sdf, cells = SDF_CELL.subn(envelope, sdf)
    for name, (kind, required) in remaining.items():
        if required:
            raise ValueError(f"missing SDF instance {name} ({kind})")
    if not cells or cells != sdf.count("(CELLTYPE"):
        raise ValueError("could not read every SDF cell")
    return sdf, merged


def compile_benches(bench, netlist, pdk, lib, work, timeout):
    """Use the same PDK functions as the mapped suite, with specify delays."""
    model = pdk / f"{lib}.v"
    compatible, arcs, pairs = unconditional_models(model.read_text())
    if not pairs:
        raise ValueError("could not identify the PDK's combinational fallback paths")
    instances = mapped_instances(netlist.read_text(), arcs, lib)
    model = work / "cell_models.v"
    model.write_text(compatible)
    for mode in DELAY_MODES:
        command = ["iverilog", "-gspecify", f"-T{mode}", "-s", "tb_select_timing",
                   "-o", f"select-{mode}.vvp", str(bench), str(netlist),
                   str(pdk / "primitives.v"), str(model)]
        with (work / f"compile-{mode}.log").open("w") as log:
            proc = subprocess.run(command, cwd=work, stdout=log, stderr=log,
                                  timeout=timeout)
        if proc.returncode:
            raise ValueError(f"Icarus -T{mode} compilation failed (see compile-{mode}.log)")
    return model, pairs, instances


def bench_result(output):
    """An incomplete or partially annotated run cannot produce a verdict."""
    for line in output.splitlines():
        if "SDF ERROR" in line or ("SDF WARNING" in line
                                   and "TIMINGCHECK not supported" not in line):
            raise ValueError("cell-delay annotation failed: " + line.split(": ")[-1])
    results = RESULT.findall(output)
    if len(results) != 1:
        raise ValueError("missing or ambiguous select timing result")
    cases, windows, violations = map(int, results[0])
    if (cases, windows) != (BENCH_CASES, READ_WINDOWS):
        raise ValueError(f"incomplete select timing sweep: {cases} cases, {windows} windows")
    return {"cases": cases, "read_windows": windows, "violations": violations,
            "examples": [line for line in output.splitlines()
                         if line.startswith("select mismatch:")]}


def simulate(work, sdf_path, mode, timeout):
    proc = subprocess.run(["vvp", f"select-{mode}.vvp", "-sdf-warn",
                           f"+sdf={sdf_path.name}"],
                          cwd=work, capture_output=True, text=True, timeout=timeout)
    log = f"{sdf_path.stem}-{mode}.log"
    (work / log).write_text(proc.stdout + proc.stderr)
    if proc.returncode:
        raise ValueError(f"vvp -T{mode} exited {proc.returncode} (see {log})")
    return bench_result(proc.stdout + proc.stderr)

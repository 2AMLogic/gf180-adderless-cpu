"""Icarus cell-delay simulation for the DR-0003 select windows."""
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
    r"(?m)^\s*(?:ifnone\s+)?\(\s*(?:(?:pos|neg)edge\s+)?(\w+)\s*=>\s*\(?\s*(\w+)")
# One delay covers both edges; an empty one, (), marks an edge the arc cannot
# produce.
DELAY = r"(\((?:[\d.-]+::[\d.-]+)?\))"
IOPATH = rf"\(IOPATH (\w+) (\w+) {DELAY}(?: {DELAY})?\)"
SDF_ARC = re.compile(
    rf"(?m)^    (?:{IOPATH}|\(COND [^\n]+\n     {IOPATH}\))\n")
SDF_CELL = re.compile(r'(?ms)^ \(CELL\n  \(CELLTYPE "(\w+)"\).*?^ \)\n')
ROOT_WIRES = re.compile(
    r'(?m)^ \(CELL\n  \(CELLTYPE "adderless_core"\)\n  \(INSTANCE\)\n'
    r'  \(DELAY\n   \(ABSOLUTE\n((?:    \(INTERCONNECT [^\n]+\)\n)+)'
    r'   \)\n  \)\n \)\n'
)
ZERO_WIRE = re.compile(r"    \(INTERCONNECT \S+ \S+(?: \(0\.0+::0\.0+\))+\)")
RESULT = re.compile(
    r"(?m)^SELECT_TIMING_RESULT cases=(\d+) windows=(\d+) violations=(\d+)$"
)


def unconditional_models(text):
    """-> (models, {module: {(input, output)}}, fallback pairs merged)."""
    text, pairs = FALLBACK_PAIR.subn(r"ifnone (\1 => \2) = \3;", text)

    def plain(block):
        return re.sub(r"\bifnone\b", "", CONDITIONAL_PATH.sub("", block[0]))

    text = SPECIFY.sub(plain, text)
    arcs = {}
    for module in MODULE.finditer(text):
        for block in SPECIFY.findall(module[0]):
            arcs.setdefault(module[1], set()).update(MODEL_PATH.findall(block))
    return text, arcs, pairs


def delay_envelope(delays):
    """SDF delay values -> the one that brackets every minimum and maximum."""
    present = [tuple(map(float, d[1:-1].split("::")))
               for d in delays if d != "()"]
    if not present:
        return "()"
    lows, highs = zip(*present)
    return f"({min(lows):.5f}::{max(highs):.5f})"


def cell_only_sdf(sdf, arcs):
    """Strip zero-delay wires and give every cell pin pair one delay envelope,
    over all its conditions and edges. Raise unless the SDF and the models
    name the same pin pairs: an unannotated path keeps a placeholder delay."""
    root = ROOT_WIRES.search(sdf)
    if not root or not all(ZERO_WIRE.fullmatch(line)
                           for line in root[1].splitlines()):
        raise ValueError("expected zero-delay SDF interconnect for the core")
    sdf = sdf[:root.start()] + sdf[root.end():]
    if "(INTERCONNECT" in sdf or "(IOPATH" not in sdf:
        raise ValueError("expected cell-only SDF after stripping zero-delay wires")
    merged = 0

    def envelope(cell):
        nonlocal merged
        found = {}
        for arc in SDF_ARC.finditer(cell[0]):
            groups = arc.groups()
            source, target, rise, fall = groups[:4] if groups[0] else groups[4:]
            found.setdefault((source, target), []).append((rise, fall or rise))
        if set(found) != arcs.get(cell[1], set()):
            raise ValueError(f"SDF and model paths differ for {cell[1]}")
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
            raise ValueError(f"unsupported SDF delay entry in {cell[1]}")
        return body

    sdf, cells = SDF_CELL.subn(envelope, sdf)
    if not cells or cells != sdf.count("(CELLTYPE"):
        raise ValueError("could not read every SDF cell")
    return sdf, merged


def compile_benches(bench, netlist, pdk, lib, work, timeout):
    """Use the same PDK functions as the mapped suite, with specify delays."""
    model = pdk / f"{lib}.v"
    compatible, arcs, pairs = unconditional_models(model.read_text())
    if not pairs:
        raise ValueError("could not identify the PDK's combinational fallback paths")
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
    return model, pairs, arcs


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

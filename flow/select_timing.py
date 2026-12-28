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
ARC_DELAYS = r"\(([\d.-]+)::([\d.-]+)\) \(([\d.-]+)::([\d.-]+)\)"
SDF_PAIR = re.compile(
    rf"(?m)^    \(IOPATH (\w+) (\w+) {ARC_DELAYS}\)\n"
    rf"    \(IOPATH \1 \2 {ARC_DELAYS}\)$"
)
ROOT_WIRES = re.compile(
    r'(?m)^ \(CELL\n  \(CELLTYPE "adderless_core"\)\n  \(INSTANCE\)\n'
    r'  \(DELAY\n   \(ABSOLUTE\n((?:    \(INTERCONNECT [^\n]+\)\n)+)'
    r'   \)\n  \)\n \)\n'
)
ZERO_WIRE = re.compile(r"    \(INTERCONNECT \S+ \S+(?: \(0\.0+::0\.0+\))+\)")
RESULT = re.compile(
    r"(?m)^SELECT_TIMING_RESULT cases=(\d+) windows=(\d+) violations=(\d+)$"
)


def cell_only_sdf(sdf):
    """Strip zero-delay wires and merge the two fallback IOPATH envelopes."""
    root = ROOT_WIRES.search(sdf)
    if not root or not all(ZERO_WIRE.fullmatch(line)
                           for line in root[1].splitlines()):
        raise ValueError("expected zero-delay SDF interconnect for the core")
    sdf = sdf[:root.start()] + sdf[root.end():]
    if "(INTERCONNECT" in sdf or "(IOPATH" not in sdf:
        raise ValueError("expected cell-only SDF after stripping zero-delay wires")

    def bracket(match):
        source, target, *values = match.groups()
        lo_rise, hi_rise, lo_fall, hi_fall, alt_lo_rise, alt_hi_rise, \
            alt_lo_fall, alt_hi_fall = map(float, values)
        rise = f"{min(lo_rise, alt_lo_rise):.5f}::{max(hi_rise, alt_hi_rise):.5f}"
        fall = f"{min(lo_fall, alt_lo_fall):.5f}::{max(hi_fall, alt_hi_fall):.5f}"
        return f"    (IOPATH {source} {target} ({rise}) ({fall}))"

    return SDF_PAIR.subn(bracket, sdf)


def compile_benches(bench, netlist, pdk, lib, work, timeout):
    """Use the same PDK functions as the mapped suite, with specify delays."""
    model = pdk / f"{lib}.v"
    compatible, pairs = FALLBACK_PAIR.subn(r"ifnone (\1 => \2) = \3;",
                                          model.read_text())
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
    return model, pairs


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
    proc = subprocess.run(["vvp", f"select-{mode}.vvp", f"+sdf={sdf_path.name}"],
                          cwd=work, capture_output=True, text=True, timeout=timeout)
    log = f"{sdf_path.stem}-{mode}.log"
    (work / log).write_text(proc.stdout + proc.stderr)
    if proc.returncode:
        raise ValueError(f"vvp -T{mode} exited {proc.returncode} (see {log})")
    return bench_result(proc.stdout + proc.stderr)

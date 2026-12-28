"""CPU implementation-flow evidence for rtl/adderless_core.v (issue #81).

Runs the CPU through synthesis, the DR-0001 structural no-adder check
(plus a CPU control with a gate-built ripple adder inserted), the
mapped-netlist CPU suite (plus its ADDERLESS_MUTATE control) and the
five-view DR-0006 timing estimates, from the committed requests, and
writes or checks one evidence record per step.  Same write/check
pattern and statuses as flow/flow_smoke.py.

Mapping boundary.  The synthesized module is `adderless_core`: the
one-line tri-state resolution in rtl/adderless_cpu.v (`assign data =
data_oe ? data_o : 8'bz`) is RTL in every simulation view, mapped and
not, and the structural check and the timing estimates see `data_i`,
`data_o` and `data_oe` as core ports.  DR-0001's `addf`/`addh`
exclusion is `constraints.dont_use` in flow/request-synth-cpu.json.

Simulation boundary.  The state map (flow/build/cpu/state-map*.json)
names the library flip-flops of each architectural register, derived
from the netlist and the Yosys state-machine recoding table of its
own synthesis log; verification/cpu_bench.py reads it through
ADDERLESS_STATE_MAP.

Steps: synth -> elaborate -> noadder; control (its own synthesis and
check); sim and sim_control (each synthesizes its netlist first); sta.
A step whose input step is BLOCKED is recorded BLOCKED (not reached).

Statuses and exit codes
  PASS 0      every step reached a verdict, every gate is met and, in
              check mode, the committed evidence reproduces
  FAIL 1      a gate is unmet (a failing structural check is a design
              verdict), or the committed evidence does not reproduce
  BLOCKED 2   the pinned toolchain or a host engine is missing, klt or
              yosys produced no report, a report lacks evidence, or a
              step could not run.  A BLOCKED record never replaces
              committed evidence
"""

from __future__ import annotations

import argparse
import copy
import datetime
import hashlib
import importlib.util
import json
import os
import re
import shutil
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
FLOW_REL = Path("flow")
EVID = REPO / FLOW_REL / "evidence"
BUILD_REL = FLOW_REL / "build"
WORK = BUILD_REL / "cpu"
VEVID = REPO / "verification" / "evidence"
KLT_TIMEOUT_S = 3600
LIB = "gf180mcu_fd_sc_mcu7t5v0"
PDK_VARIANT = "gf180mcuC"
RTL = ["rtl/adderless_core.v", "rtl/adderless_cpu.v"]
CORNERS = ["ss_n40C_4v50", "ss_125C_4v50", "tt_025C_5v00",
           "ff_n40C_5v50", "ff_125C_5v50"]
CLOCK_NS = 100.0
STEP_ORDER = ["synth", "elaborate", "noadder", "control", "sim",
              "sim_control", "sta"]
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 2}
RANK = {"PASS": 0, "FAIL": 1, "BLOCKED": 2}
MUST_FAIL = ("dr0005_taken_jz_table", "dr0005_conditional_branch_tables")
INC_TEXT = "    wire [7:0] inc_result = rs ^ inc_toggle;\n"
ADD_TEXT = """    // CONTROL (issue #81): INC computes A + rs with a gate-built ripple adder.
    wire [7:0] inc_result;
    wire [8:0] ctl_c;
    assign ctl_c[0] = 1'b0;
    genvar ctl_i;
    generate for (ctl_i = 0; ctl_i < 8; ctl_i = ctl_i + 1) begin : ctl_bits
        assign inc_result[ctl_i] = a[ctl_i] ^ rs[ctl_i] ^ ctl_c[ctl_i];
        assign ctl_c[ctl_i + 1] = (a[ctl_i] & rs[ctl_i])
                                 | (ctl_c[ctl_i] & (a[ctl_i] ^ rs[ctl_i]));
    end endgenerate
"""


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def dump(path: Path, record: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record, indent=1, sort_keys=True) + "\n",
                    encoding="utf-8")


def drop(record: dict, path: list) -> None:
    node = record
    for key in path[:-1]:
        if not isinstance(node, dict) or key not in node:
            return
        node = node[key]
    if isinstance(node, dict):
        node.pop(path[-1], None)


def scrub(text: str, obj):
    """-> a JSON copy with machine paths and the run's scratch prefix
    removed."""
    return json.loads(json.dumps(obj).replace(str(REPO) + "/", "")
                      .replace(json.dumps(str(WORK))[1:-1], "<build>"))


def run(cmd: list, env: dict, cwd=REPO, timeout=KLT_TIMEOUT_S):
    """-> (report | None, exit | None, why-not)."""
    try:
        proc = subprocess.run(cmd, cwd=str(cwd), env=env, capture_output=True,
                              text=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, None, f"did not complete within {timeout}s"
    except OSError as exc:
        return None, None, f"cannot run {cmd[0]}: {exc}"
    for stream in (proc.stdout, proc.stderr):
        try:
            report = json.loads(stream)
            if isinstance(report, dict):
                if "error" in report:
                    return None, proc.returncode, f"error: {report['error']}"
                return report, proc.returncode, ""
        except json.JSONDecodeError:
            continue
    return None, proc.returncode, "no JSON report: " + \
        (proc.stdout[-400:] + proc.stderr[-400:])


def versions(klt: Path) -> dict:
    out = {"klt": subprocess.run([str(klt), "--version"], capture_output=True,
                                 text=True).stdout.strip()}
    for tool, flag in (("yosys", "-V"), ("openroad", "-version"),
                       ("iverilog", "-V")):
        proc = subprocess.run([tool, flag], capture_output=True, text=True)
        out[tool] = (proc.stdout + proc.stderr).strip().splitlines()[0][:160]
    return out


def block(step, cmd, versions_, extra=None) -> dict:
    return {"step": step, "klt_command": [Path(c).name for c in cmd],
            "tool_versions": versions_, "generated_at": datetime.datetime.now(
                datetime.UTC).isoformat(timespec="seconds"), **(extra or {})}


def finish(flow: dict, status: str, report=None, reasons=()) -> dict:
    flow = dict(flow)
    flow.update({"verdict": status, "reasons": list(reasons)})
    out = dict(report or {})
    out["flow"] = flow
    return out


# ------------------------------------------------------------ synthesis
def synth(klt: Path, env: dict, sources: list, top: str, outdir: Path,
          defines=None) -> dict:
    """klt synthesize into outdir (must not exist; the request is
    written beside it).  -> the response."""
    outdir.mkdir(parents=True)
    request = {"schema": "klt.synthesize.request/1", "engine": "yosys",
               "sources": [os.path.relpath(Path(p), outdir.parent)
                           for p in sources], "hdl_toplevel": top,
               "pdk": {"cell_library": LIB, "corner": "tt_025C_5v00"},
               "constraints": {"clock_period_ns": None, "dont_use": [
                   f"{LIB}__addf_*", f"{LIB}__addh_*"]},
               "outputs": {"dir": outdir.name}}
    if defines:
        request["defines"] = defines
    path = outdir.parent / f"request-{outdir.name}.json"
    dump(path, request)
    cmd = [str(klt), "synthesize", str(path), "--pdk", PDK_VARIANT,
           "--format", "json"]
    report, code, why = run(cmd, env)
    log = outdir / f"synth_{top}.run.log"
    if report is None or not log.exists():
        return {"report": None, "why": why or "no synthesis log", "cmd": cmd}
    netlist = outdir / f"{top}_synth.v"
    return {"report": report, "cmd": cmd, "netlist": netlist,
            "log": log, "text": netlist.read_text(),
            "sha": sha256(netlist), "request": request,
            "request_sha": sha256(path)}


def synth_gate(resp: dict, sha: str) -> list:
    reasons = []
    if resp.get("status") != "ok" or \
            (resp.get("structural") or {}).get("has_critical") is not False:
        reasons.append(f"status {resp.get('status')!r}")
    if resp.get("netlist_sha256") != sha:
        reasons.append("netlist sha256 differs from the response")
    excl = resp.get("cell_exclusions") or {}
    if excl.get("engine_supports_dont_use") is not True or \
            sorted(excl.get("effective") or []) != [
                f"{LIB}__addf_*", f"{LIB}__addh_*"]:
        reasons.append(f"addf/addh exclusion not in effect: {excl}")
    if any("__add" in c for c in resp.get("instance_counts_by_type", {})):
        reasons.append("adder cells in the netlist")
    return reasons


# -------------------------------------------------------------- state map
SCALARS = ["z", "c", "ie", "saved_z", "saved_c", "irq_s1", "irq_s2"]
VECTORS = {"a": 8, "r0": 8, "r1": 8, "r2": 8, "r3": 8, "r4": 8, "r5": 8,
           "r6": 8, "pc": 11, "ir": 8, "target": 11, "valid": 8, "sp": 3}


def state_map(na, netlist: str, log: str) -> dict:
    """Flops of the mapped core grouped by architectural register.  The
    state register's encoding comes from the Yosys FSM recoding table
    of the synthesis log; a binary `state` register needs no table."""
    top = na.Parser(netlist).modules()["adderless_core"]
    cells = json.loads(na.DEFAULT_CELLS.read_text())["cells"]
    alias = {}
    for lhs, rhs in top.assigns:
        for a, b in zip(lhs, rhs):
            if a[0] is not None and b[0] is not None:
                alias[a] = b

    def canon(bit):
        while bit in alias:
            bit = alias[bit]
        return bit

    flops, by_q = [], {}
    for cell, inst, pins in top.instances:
        info = cells.get(cell)
        if not info or "ff" not in info:
            continue
        q_pin = next(iter(info["outputs"]))
        index = len(flops)
        flops.append({"inst": inst, "cell": cell, "q_pin": q_pin,
                      "d_pin": "D", "q": na.bit_name(pins[q_pin][0])})
        by_q[canon(pins[q_pin][0])] = index

    def bit(name, i=None):
        return by_q.get(canon((name, i)))

    def vector(name, width):
        found = [bit(name, i) for i in range(width)]
        if None in found:
            raise ValueError(f"register {name} is not {width} flops")
        return found

    registers = {n: vector(n, w) for n, w in VECTORS.items()}
    for n in SCALARS:
        registers[n] = [bit(n)]
        if registers[n] == [None]:
            raise ValueError(f"register {n} not found")
    stack = [vector(f"stack[{i}]", 11) for i in range(8)]
    table = re.findall(r"^  ([01]{4}) -> ([01-]+)$", log, re.M)
    if table:
        bits = {}
        for binary, onehot in table:
            k = len(onehot) - 1 - onehot.index("1")
            if bit("state", k) is None:
                raise ValueError(f"one-hot state bit {k} has no flop")
            bits[int(binary, 2)] = bit("state", k)
        if sorted(bits) != list(range(12)):
            raise ValueError("recoding table is not twelve states")
    else:
        bits = vector("state", 4)
        if len(set(bits)) != 4:
            raise ValueError("state register is not four flops")
    grouped = {i for v in registers.values() for i in v} | \
        set(bits.values() if table else bits) | {i for v in stack for i in v}
    return {"flops": flops, "registers": registers, "stack": stack,
            "state": {"bits": bits, "one_hot": bool(table)},
            "unmapped": [flops[i]["q"] for i in range(len(flops))
                         if i not in grouped]}


def register_pins(smap: dict) -> dict:
    """-> {"<inst>.<D pin>": architectural register bit} of a state map."""
    named = {}
    for name, bits in smap["registers"].items():
        for i, flop in enumerate(bits):
            named[flop] = f"{name}[{i}]" if name in VECTORS else name
    for j, bits in enumerate(smap["stack"]):
        for i, flop in enumerate(bits):
            named[flop] = f"stack[{j}][{i}]"
    state = smap["state"]["bits"]
    for i, flop in (state.items() if isinstance(state, dict)
                    else enumerate(state)):
        named[flop] = f"state[{i}]"
    return {f"{f['inst']}.{f['d_pin']}": named[i]
            for i, f in enumerate(smap["flops"]) if i in named}


# ------------------------------------------------------------- no-adder
# The opcode field is control. ir[2:0] supplies the high address bits
# of a branch or call and stays data.
CONTROL_WORDS = ("state", "ir[7:3]")


def noadder(na, netlist: Path, elab: Path, out: Path) -> dict:
    code = na.main(["--netlist", str(netlist), "--elaborated", str(elab),
                    "--out", str(out),
                    *[w for name in CONTROL_WORDS for w in
                      ("--control-word", name)]])
    return {"report": json.loads(out.read_text()), "exit": code}


def compact(cones: list) -> list:
    """The archived cone inventory: every cone's endpoint, class, operand
    sources, cells and gate count; a mux's nested branches as a tally
    (the full tree is regenerated by re-running the checker)."""
    def tally(desc, acc):
        acc[desc["class"]] = acc.get(desc["class"], 0) + 1
        for key in ("when_0", "when_1"):
            if key in desc:
                tally(desc[key], acc)
    out = []
    for c in cones:
        e = {k: v for k, v in c.items() if k not in ("when_0", "when_1")}
        if "when_0" in c:
            e["branch_classes"] = {}
            tally(c, e["branch_classes"])
        out.append(e)
    return out


def noadder_verdict(result: dict) -> tuple:
    rep = result["report"]
    reasons = list(rep["failures"])
    if result["exit"] == 2:
        return "BLOCKED", ["could not run: " + "; ".join(reasons)], rep
    return ("PASS" if result["exit"] == 0 else "FAIL"), reasons, rep


def control_rejected(rep: dict, golden: dict) -> list:
    """-> [] when the control is rejected on the inserted adder: a
    two-word carry of A and one register for every carry-dependent sum
    bit 1 to 7 (bit 0 is a plain XOR), and nothing of the kind on the
    golden core.  Witnesses are compared by their words and bit, which
    the checker derives; synthesis numbers instances afresh in every
    run."""
    reasons = []
    if any("__add" in c for c in rep["cells"]):
        reasons.append("control netlist carries adder cells")
    if golden["two_word_carries"]:
        reasons.append("golden core already carries two-word carries")
    inserted = [s for s in rep["carry_signatures"]
                if s["verdict"] == "two-word carry" and "a" in s["words"]
                and any(re.fullmatch(r"r[0-6]", w) for w in s["words"])
                and s["carry_bit"] < s["bit"]]
    seen = {(w, s["bit"]) for s in inserted for w in s["words"]}
    missing = [f"r{r}[{b}]" for r in range(7) for b in range(1, 8)
               if (f"r{r}", b) not in seen]
    if missing:
        reasons.append("no two-word carry of A and a register for sum "
                       "bits " + ", ".join(missing))
    if not inserted:
        reasons.append("no two-word carry signature of A and a register "
                       "on the inserted adder")
    return reasons, inserted


# --------------------------------------------------------------- mapped sim
def fv_request(path: Path, netlist: Path, state_map_path: Path, pdk: Path,
               outdir: Path) -> Path:
    rel = lambda p: os.path.relpath(p, path.parent)  # noqa: E731
    doc = {"sources": [rel(netlist), rel(REPO / "rtl/adderless_cpu.v"),
                       rel(REPO / "verification/tb_cpu.v"),
                       rel(pdk / "primitives.v"),
                       rel(pdk / "gf180mcu_fd_sc_mcu7t5v0.v")],
           "hdl_toplevel": "tb_cpu", "engine": "icarus",
           "testbench": {"module": "test_cpu",
                         "search_path": rel(REPO / "verification")},
           "options": {"random_seed": 1, "defines": {"FUNCTIONAL": None}},
           "env": {"ADDERLESS_STATE_MAP": str(state_map_path)}}
    dump(path, doc)
    return path


def request_identity(path: Path, pdk: Path) -> str:
    """SHA-256 of an fv request with its paths named from the checkout or
    the PDK model directory, so it does not depend on where either is."""
    doc = json.loads(path.read_text())

    def name(value):
        full = Path(os.path.normpath(path.parent / value))
        for root, prefix in ((pdk, "<pdk>/"), (REPO, "")):
            if full.is_relative_to(root):
                return prefix + full.relative_to(root).as_posix()
        return str(full)

    doc["sources"] = [name(s) for s in doc["sources"]]
    doc["testbench"]["search_path"] = name(doc["testbench"]["search_path"])
    doc["env"] = {k: name(v) for k, v in doc["env"].items()}
    return hashlib.sha256(json.dumps(doc, sort_keys=True).encode()).hexdigest()


def sim_record(report: dict, klt: Path, claim: str, defines: dict,
               netlist_sha: str, state_map_sha: str, request_sha: str,
               models_sha: dict) -> dict:
    out = copy.deepcopy(report)
    env = out.get("environment", {})
    for k in ("results_xml", "test_log", "build_log"):
        env.pop(k, None)
    env["env"] = {"ADDERLESS_STATE_MAP": "<build>/state map"}
    for t in out.get("tests", []):
        t.pop("real_time_s", None)
    out["provenance"] = {
        "claim": claim, "netlist_sha256": netlist_sha,
        "state_map_sha256": state_map_sha, "request_sha256": request_sha,
        "cell_models_sha256": models_sha, "klt_version": klt,
        "defines": defines}
    return out


def sim_verdict(record: dict, control: bool) -> tuple:
    tests = {t["name"]: t for t in record.get("tests", [])}
    if len(tests) != 35:
        return "BLOCKED", [f"{len(tests)} tests ran; report status "
                           f"{record.get('status')}"], record
    if not control:
        bad = [n for n, t in tests.items() if t["status"] != "passed"]
        return ("PASS" if record.get("status") == "pass" and not bad
                else "FAIL"), bad, record
    for name in MUST_FAIL:
        t = tests.get(name, {})
        if t.get("status") != "failed" or \
                t.get("error_type") != "AssertionError" or \
                "cycle table differs" not in t.get("error_message", ""):
            return "FAIL", [f"mutant did not fail {name} on the branch "
                            f"cycle table: {t.get('status')} "
                            f"{t.get('error_type')}"], record
    other = [n for n, t in tests.items() if t["status"] != "passed"
             and n not in MUST_FAIL]
    return "PASS", [f"mutant also fails {other}"], record


# --------------------------------------------------------------------- sta
def sta_request(path: Path, netlist: Path, load_pf: float, slew_ns: float):
    """The DR-0006 core-boundary budgets at CLOCK_NS.  The netlist is
    copied beside the request: klt sta hands OpenROAD a repo-relative
    path but runs it in the request's directory (klayout-tools #11417)."""
    half, quarter, eighth = CLOCK_NS / 2, CLOCK_NS / 4, CLOCK_NS / 8
    ins = {"prog_data": (1.0, 3 * quarter), "data_i": (half, 3 * quarter),
           "irq": (0.0, half), "rst_n": (half, half)}
    # valid_at: when after the launch edge DR-0003/DR-0006 need the pin
    outs = {"prog_addr": quarter, "select": CLOCK_NS - eighth,
            "strobe": CLOCK_NS - quarter, "data_o": CLOCK_NS - quarter,
            "data_oe": CLOCK_NS - quarter, "ack": eighth, "halt": quarter}
    widths = {"prog_data": 8, "data_i": 8, "prog_addr": 11, "select": 8,
              "strobe": 8, "data_o": 8}
    shutil.copyfile(netlist, path.parent / netlist.name)
    doc = {"schema": "klt.sta.request/1", "verilog": netlist.name,
        "hdl_toplevel": "adderless_core",
        "pdk": {"cell_library": LIB, "corners": CORNERS},
        "constraints": {
            "clock_port": "clk", "clock_period_ns": CLOCK_NS,
            "clock_uncertainty_ns": 0.5,
            "input_transition_ns": slew_ns, "output_load_pf": load_pf,
            "false_path_from": ["irq"],
            "input_delays": {}, "output_delays": {}}, "geometry_source":
        "netlist_estimate"}
    for name, (lo, hi) in ins.items():
        ports = [f"{name}[{i}]" for i in range(widths[name])] \
            if name in widths else [name]
        for port in ports:
            doc["constraints"]["input_delays"][port] = {"min_ns": lo,
                                                        "max_ns": hi}
    for name, valid_at in outs.items():
        ports = [f"{name}[{i}]" for i in range(widths[name])] \
            if name in widths else [name]
        for port in ports:
            doc["constraints"]["output_delays"][port] = {
                "min_ns": -1.0, "max_ns": CLOCK_NS - valid_at}
    dump(path, doc)
    return path


def sta_gate(report: dict) -> list:
    """-> [] when the response holds all five views, each with its setup
    and hold slack and limiting path.  Negative slack is an estimate."""
    reasons = []
    if report.get("status") != "ok":
        reasons.append(f"status {report.get('status')!r}")
    corners = report.get("corners") or []
    got = [c.get("corner") for c in corners]
    if sorted(map(str, got)) != sorted(CORNERS):
        reasons.append(f"views returned {got}, not the five requested")

    def number(value):
        return isinstance(value, (int, float)) and not isinstance(value, bool)

    for c in corners:
        for slack, key in (("worst_slack_ns", "worst_setup_path"),
                           ("worst_hold_slack_ns", "worst_hold_path")):
            path = c.get(key) or {}
            if not number(c.get(slack)) or path.get("status") != "ok" or \
                    not number(path.get("slack_ns")) or \
                    not path.get("startpoint") or not path.get("endpoint"):
                reasons.append(f"{c.get('corner')}: no {key} measurement")
    return reasons


# --------------------------------------------------------------------- main
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    args = ap.parse_args()
    klt = Path(args.venv) / "bin" / "klt"
    env = dict(os.environ, PDK=PDK_VARIANT)

    pin = load_module("toolchain_pin", REPO / "layout/toolchain_pin.py")
    try:
        problems = pin.check_pin(klt, pin.load_pin(str(REPO)), needed=[
            "synthesize", "functional-verification", "sta"])
    except pin.PinError as exc:
        problems = [str(exc)]
    if problems:
        for p in problems:
            print(f"BLOCKED: toolchain pin: {p}")
        return EXIT["BLOCKED"]
    missing = [b for b in ("yosys", "openroad", "iverilog", "vvp")
               if shutil.which(b) is None]
    if missing:
        print(f"BLOCKED: host engine(s) not on PATH: {', '.join(missing)}")
        return EXIT["BLOCKED"]
    na = load_module("check_no_adder", REPO / "tools/check_no_adder.py")
    found = subprocess.run([str(klt), "pdk", "find", "--format", "json",
                            "--pdk", PDK_VARIANT], capture_output=True,
                           text=True, env=env, check=True).stdout
    pdk = Path(json.loads(found)["root"]) / PDK_VARIANT / \
        "libs.ref" / LIB / "verilog"
    models = {n: sha256(pdk / n) for n in
              ("primitives.v", "gf180mcu_fd_sc_mcu7t5v0.v")}
    shutil.rmtree(REPO / BUILD_REL / "synth-cpu", ignore_errors=True)
    shutil.rmtree(REPO / WORK, ignore_errors=True)
    (REPO / WORK).mkdir(parents=True)
    vers = versions(klt)
    print("toolchain: " + json.dumps(vers))
    records, results, files, published = {}, {}, {}, {}

    def record(step, status, report=None, reasons=(), cmd=None, extra=None):
        records[step] = finish(block(step, cmd or [], vers, extra), status,
                               report, reasons)
        results[step] = status
        print(f"{step}: {status}" + ("" if not reasons else
                                     " -- " + "; ".join(map(str, reasons[:4]))))

    # synth
    work = REPO / BUILD_REL / "synth-cpu"
    resp = None
    try:
        work.mkdir(parents=True)
        request_path = REPO / "flow/request-synth-cpu.json"
        cmd = [str(klt), "synthesize", str(request_path), "--pdk",
               PDK_VARIANT, "--format", "json"]
        resp, code, why = run(cmd, env)
        log = work / "synth_adderless_core.run.log"
        netlist = work / "adderless_core_synth.v"
        if resp is None or not log.exists() or not netlist.exists():
            raise RuntimeError(why or "synthesis artifacts missing")
    except (OSError, RuntimeError) as exc:
        record("synth", "BLOCKED", reasons=[str(exc)], cmd=cmd)
        resp = None
    if resp is not None:
        rtl = {r: sha256(REPO / r) for r in RTL}
        reasons = synth_gate(resp, sha256(netlist))
        prov = resp.get("provenance", {})
        summary = {
            "rtl_sha256": rtl, "request_sha256": sha256(request_path),
            "netlist_sha256": resp.get("netlist_sha256"),
            "cell_library": LIB, "corner": "tt_025C_5v00",
            "pdk": prov.get("pdk"), "deck": prov.get("deck"),
            "instance_count": resp.get("instance_count"),
            "area_um2": resp.get("area_um2"),
            "sequential_area_um2": resp.get("sequential_area_um2"),
            "cells": resp.get("instance_counts_by_type"),
            "cell_exclusions": resp.get("cell_exclusions"),
            "abc_timing": resp.get("timing")}
        record("synth", "PASS" if not reasons else "FAIL", summary, reasons,
               cmd, {"rtl_sha256": rtl})
        files["netlist"], files["log"] = netlist, log
        files["sha"] = summary["netlist_sha256"]

    def netlist_of(step):
        return records[step]["flow"]["verdict"] != "BLOCKED"

    # elaborate + noadder + control
    if netlist_of("synth"):
        netlist, log = files["netlist"], files["log"]
        elab = REPO / WORK / "elab.json"
        proc = subprocess.run(
            ["yosys", "-q", "-p", f"read_verilog {RTL[0]}; hierarchy -top "
             f"adderless_core; proc; write_json {elab}"], cwd=REPO,
            capture_output=True, text=True)
        if proc.returncode or not elab.exists():
            record("elaborate", "BLOCKED", reasons=[proc.stderr[-300:]])
        else:
            record("elaborate", "PASS", {"elaborated_sha256": sha256(elab),
                                          "yosys": vers["yosys"]})
            out = REPO / WORK / "no-adder-cpu.json"
            result = noadder(na, netlist, elab, out)
            status, reasons, rep = noadder_verdict(result)
            cones = compact(rep["cones"])
            try:
                pins = register_pins(state_map(na, netlist.read_text(),
                                               log.read_text()))
                for cone in cones:
                    if cone["output"] in pins:
                        cone["register"] = pins[cone["output"]]
            except (ValueError, KeyError) as exc:
                status, reasons = "BLOCKED", [f"state map: {exc}"]
            record("noadder", status, {
                "netlist_sha256": files["sha"], "verdict":
                rep["verdict"], "failures": rep["failures"], "incomplete":
                rep["incomplete"], "carry_signatures":
                rep["carry_signatures"], "two_word_carries":
                rep["two_word_carries"], "excluded_signatures":
                rep["excluded_signatures"], "exclusion_scope":
                rep["exclusion_scope"], "words": rep["words"],
                "step_words": rep["step_words"],
                "cones": cones, "premapping": rep["premapping"],
                "inputs": rep["inputs"]}, reasons)

            # control: INC replaced by a gate-built ripple adder of A and rs
            ctl_dir = REPO / WORK / "control"
            ctl_dir.mkdir(parents=True, exist_ok=True)
            text = (REPO / RTL[0]).read_text()
            if text.count(INC_TEXT) != 1:
                record("control", "BLOCKED", reasons=[
                    "INC line not found once in " + RTL[0]])
            else:
                ctl_rtl = ctl_dir / "adderless_core_ctl.v"
                ctl_rtl.write_text(text.replace(INC_TEXT, ADD_TEXT))
                cs = synth(klt, env, [ctl_rtl, REPO / RTL[1]],
                           "adderless_core", ctl_dir / "synth")
                if cs["report"] is None:
                    record("control", "BLOCKED", reasons=[cs["why"]], cmd=cs["cmd"])
                else:
                    reasons = synth_gate(cs["report"], cs["sha"])
                    celab = ctl_dir / "elab.json"
                    subprocess.run(["yosys", "-q", "-p",
                                    f"read_verilog {ctl_rtl.name}; hierarchy -top "
                                    "adderless_core; proc; write_json "
                                    f"{celab}"], cwd=ctl_dir, capture_output=True,
                                   text=True, check=True)
                    cres = noadder(na, cs["netlist"], celab,
                                   ctl_dir / "no-adder.json")
                    cstatus, creasons, crep = noadder_verdict(cres)
                    if cstatus == "BLOCKED":
                        record("control", "BLOCKED", reasons=creasons)
                    else:
                        inserted_r, inserted = control_rejected(crep, rep)
                        reasons += inserted_r
                        reasons += ([] if cres["exit"] == 1 else
                                    ["control check did not fail"])
                        record("control", "PASS" if not reasons else "FAIL", {
                            "netlist_sha256": cs["sha"],
                            "inserted": "INC = A + rs, gate-built ripple adder",
                            "inserted_signatures": inserted,
                            "carry_signature_count": len(
                                crep["carry_signatures"]),
                            "two_word_carries": crep["two_word_carries"],
                            "excluded_signatures": crep["excluded_signatures"],
                            "exclusion_scope": crep["exclusion_scope"],
                            "incomplete": crep["incomplete"],
                            "failures": crep["failures"][:40]}, reasons,
                            cs["cmd"])

    # mapped simulation: golden, then the ADDERLESS_MUTATE control
    pdk_models = pdk
    for step, defines, claim in (
            ("sim", {}, "the mapped CPU core passes the directed tests of "
             "verification/test_cpu.py under Icarus at zero delay with the "
             "PDK's functional cell models, inside the RTL tri-state wrapper"),
            ("sim_control", {"ADDERLESS_MUTATE": None},
             "negative control: the mapped ADDERLESS_MUTATE core (taken "
             "conditional branch one cycle short) fails the branch cycle "
             "tables of the same suite")):
        if not netlist_of("synth"):
            record(step, "BLOCKED", reasons=["not reached: synthesis BLOCKED"])
            continue
        sdir = REPO / WORK / step
        sdir.mkdir(parents=True, exist_ok=True)
        s = synth(klt, env, [REPO / r for r in RTL], "adderless_core",
                  sdir / "synth", defines or None)
        if s["report"] is None:
            record(step, "BLOCKED", reasons=[s["why"]], cmd=s["cmd"])
            continue
        try:
            smap = state_map(na, s["text"], s["log"].read_text())
        except (ValueError, KeyError) as exc:
            record(step, "BLOCKED", reasons=[f"state map: {exc}"], cmd=s["cmd"])
            continue
        smap_path = sdir / "state-map.json"
        dump(smap_path, smap)
        req = fv_request(sdir / "request.json", s["netlist"], smap_path,
                         pdk_models, sdir)
        cmd = [str(klt), "functional-verification", str(req), "--outdir",
               str(sdir / "run"), "--format", "json"]
        report, code, why = run(cmd, env)
        if report is None:
            record(step, "BLOCKED", reasons=[why], cmd=cmd)
            continue
        rec = sim_record(report, vers["klt"], claim, defines, s["sha"],
                         sha256(smap_path), request_identity(req, pdk_models),
                         models)
        status, reasons, _ = sim_verdict(rec, step == "sim_control")
        if step == "sim" and status == "PASS" and s["sha"] != files["sha"]:
            status, reasons = "FAIL", ["simulated netlist is not the "
                                       "synthesized one (sha256 differs)"]
        rec = json.loads(json.dumps(rec).replace(str(REPO) + "/", ""))
        name = "cpu-mapped.json" if step == "sim" else "cpu-mapped-control.json"
        if status != "BLOCKED":
            published[step] = (VEVID / name, rec)
        extra = {"state_map_sha256": sha256(smap_path),
                 "state_register_one_hot": smap["state"]["one_hot"],
                 "unmapped_flops": smap["unmapped"], "request": json.loads(
                     json.dumps(s["request"]))}
        record(step, status, rec, reasons, cmd, extra)
        if args.write:
            VEVID.mkdir(parents=True, exist_ok=True)
            target = VEVID / name
            if status == "PASS" or (step == "sim" and status == "FAIL"):
                target.write_text(json.dumps(rec, indent=1, sort_keys=True)
                                  + "\n")
                print(f"WROTE {target.relative_to(REPO)} verdict={status}")

    # five-view timing estimates, both electrical endpoints
    if netlist_of("synth"):
        for label, load, slew in (("max", 0.05, 1.0), ("min", 0.01, 0.1)):
            sdir = REPO / WORK / f"sta-{label}"
            sdir.mkdir(parents=True, exist_ok=True)
            req = sta_request(sdir / "request.json",
                              files["netlist"], load, slew)
            cmd = [str(klt), "sta", str(req), "--pdk", PDK_VARIANT, "--format",
                   "json"]
            report, code, why = run(cmd, env)
            if report is None:
                record("sta", "BLOCKED", reasons=[why], cmd=cmd)
                break
            for corner in report.get("corners") or []:
                drop(corner, ["engine_log"])
            for path in (["provenance", "klt_version"],
                         ["provenance", "klt_git_commit"],
                         ["provenance", "klt_reinstall_spec"],
                         ["provenance", "klayout_version"],
                         ["provenance", "pdk"], ["verilog_path"],
                         ["environment"], ["logs"], ["sdc"],
                         ["script_path"], ["log_path"]):
                drop(report, path)
            report["flow_estimates"] = {
                "load_pf": load, "input_transition_ns": slew,
                "clock_period_ns": CLOCK_NS, "geometry_source":
                "netlist_estimate", "netlist_sha256": files["sha"],
                "corners": CORNERS}
            reasons = sta_gate(report)
            record("sta-" + label, "BLOCKED" if reasons else "PASS", report,
                   reasons, cmd)

    if args.write:
        write_evidence(records)
        worst = max((RANK[v] for v in results.values()), default=2)
        print(f"flow-cpu: {[k for k, v in RANK.items() if v == worst][0]}")
        return worst
    return check(records, results, published)


def write_evidence(records: dict) -> None:
    """Write each step's record.  A blocked run is no result: its record
    goes to the build directory and the committed evidence stands."""
    for step, rec in records.items():
        blocked = rec["flow"]["verdict"] == "BLOCKED"
        path = (REPO / WORK / f"blocked-{step}.json") if blocked \
            else EVID / f"cpu-{step}.json"
        dump(path, scrub_step(step, rec))
        print(f"WROTE {path.relative_to(REPO)} verdict={rec['flow']['verdict']}")


def scrub_step(step: str, rec: dict) -> dict:
    """The committable form: machine paths, run ids and klt's own
    version provenance dropped (the flow block's versions stay)."""
    out = json.loads(json.dumps(rec).replace(str(REPO) + "/", ""))
    for path in (["run_id"], ["provenance"], ["environment", "engine_version"],
                 ["environment", "results_xml"], ["environment", "test_log"],
                 ["environment", "build_log"], ["script_path"],
                 ["netlist_path"], ["run_script_path"], ["logs"],
                 ["flow", "generated_at"], ["flow", "klt_command"],
                 ["environment", "env"]):
        drop(out, path)
    return out


def check(records: dict, results: dict, published: dict) -> int:
    """Check mode: the committed evidence must reproduce, and an unmet
    gate is still a failure whatever the evidence says."""
    worst = max((RANK[v] for v in results.values()), default=2)
    pairs = [(step, EVID / f"cpu-{step}.json", scrub_step(step, rec))
             for step, rec in records.items()
             if rec["flow"]["verdict"] != "BLOCKED"]
    pairs += [(step, path, rec) for step, (path, rec) in published.items()]
    for step, path, fresh in pairs:
        if not path.exists():
            print(f"BLOCKED: no committed evidence at {path.relative_to(REPO)}")
            return 2
        committed = json.loads(path.read_text())
        diffs = diff_paths(committed, fresh)
        if diffs:
            worst = max(worst, 1)
            print(f"{step}: committed evidence FAILS to reproduce at "
                  + ", ".join(diffs[:8]))
    print("flow-cpu: " + ["PASS", "FAIL", "BLOCKED"][worst])
    return worst


def diff_paths(a, b, prefix="") -> list:
    if isinstance(a, dict) and isinstance(b, dict):
        out = []
        for key in sorted(set(a) | set(b)):
            if key not in a or key not in b:
                out.append(f"{prefix}/{key}")
            else:
                out.extend(diff_paths(a[key], b[key], f"{prefix}/{key}"))
        return out
    if isinstance(a, list) and isinstance(b, list) and len(a) == len(b):
        out = []
        for i, (x, y) in enumerate(zip(a, b)):
            out.extend(diff_paths(x, y, f"{prefix}/{i}"))
        return out
    return [] if a == b else [prefix or "/"]


if __name__ == "__main__":
    sys.exit(main())

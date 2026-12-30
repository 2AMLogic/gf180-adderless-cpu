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

Mapped agreement.  Each simulation step also runs the DR-0005 agreement
suite (verification/test_agreement.py, unchanged) on its hold-repaired
netlist and state map: the assembler's images, the simulator's traces
and the mapped core's pins and architectural state must agree cycle for
cycle, the mapped core's traces must reproduce the committed RTL traces
(verification/agreement/traces/), and the ADDERLESS_MUTATE control must
fail every program with a taken conditional branch on the comparator's
own report -- the rule tools/agreement.py enforces on the RTL, applied
to the netlist the timing estimates time.

Steps: synth -> elaborate -> hold -> noadder; control (its own synthesis and
check); sim and sim_control (each synthesizes its netlist first); sta;
select-timing.
A step whose input step is BLOCKED is recorded BLOCKED (not reached).

Hold repair (`hold`).  The DR-0006 budgets ask 1 ns of hold on every
output pin and 0.5 ns of uncertainty, 1.5 ns at the pin, and a bare
gf180mcu flip-flop launches in 0.4-1.0 ns: no RTL change can hold a pin
that is a register output, so the synthesized netlist is repaired before
anything else reads it.  `openroad repair_timing -hold` runs at each of
the five views with the hold-worst electrical endpoint (the minimum load
and transition, the fastest launch), worst view first, each run reading
the previous netlist, under the same constraints the sta step times
against and with no placement and no wire parasitics (zero wire delay is
the pessimistic side for hold).  Every later step -- the structural
check, both simulations and the timing estimates -- reads the repaired
netlist; the synth record names the netlist as synthesized.  OpenROAD
renames the nets it splits, so each state map is still derived from the
netlist as synthesized (same flip-flop instances, their names intact)
and names that netlist's sha256.

OUT release (`sta`).  Before the first hold view, isolate_oe gives the
data_oe pin and the enable's internal loads separate chains off the
flip-flop, to meet both hold and the DR-0003 release deadline.  At each electrical
endpoint, OpenROAD checks the falling enable on the final netlist in
addition to klt's setup and hold estimates.

Select continuity (`select-timing`). Simulate the repaired netlist with
OpenROAD's cell delays at each STA view. Check the entire select vector
through each IN aperture and between consecutive reads.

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
import fcntl
import copy
import datetime
import hashlib
import importlib.util
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import threading
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
# `verification` must come first: it holds the `agreement` package, which
# tools/agreement.py would otherwise shadow.
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "verification"))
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
OUT_RELEASE_NS = 5.0  # DR-0003: release after the OUT capture edge
# The enable flip-flop drives nothing but these two chains (isolate_oe): the
# data_oe pin has its own, and the enable's internal loads theirs.  Each
# inverts an even number of times.  place-and-route's repair_design removes
# the buffers, not the inverters, so the routed pin keeps inv_1 -> inv_20
# and the flip-flop stays off both the pin load and the internal fanout.
# The buffers give the netlist estimates (no clock latency) their hold.
OE_PIN_CHAIN = ("inv_1", "buf_16", "buf_1", "inv_20")
OE_LOAD_CHAIN = ("inv_1", "inv_8")
# Hold is worst at the fastest launch: the fast views first, then the
# typical and slow ones (their flip-flops need longer hold times).
HOLD_ORDER = ["ff_n40C_5v50", "ff_125C_5v50", "tt_025C_5v00",
              "ss_n40C_4v50", "ss_125C_4v50"]
HOLD_LOAD_PF, HOLD_SLEW_NS = 0.01, 0.1
STA_VIEWS = (("max", 0.05, 1.0), ("min", HOLD_LOAD_PF, HOLD_SLEW_NS))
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


def stop_process_group(proc: subprocess.Popen) -> None:
    """Stop a tool and its engines before the caller touches their files."""
    try:
        os.killpg(proc.pid, signal.SIGKILL)
    except ProcessLookupError:
        pass
    proc.communicate()
    # An orphan may have redirected its output and outlived communicate().
    # A zombie has already closed its files and cannot write any more.
    while True:
        table = subprocess.check_output(["ps", "-A", "-o", "pgid=,stat="],
                                        env={"PATH": os.defpath}, text=True)
        if not any(group == str(proc.pid) and not state.startswith("Z")
                   for group, state in (line.split() for line in table.splitlines())):
            return
        time.sleep(0.05)


def terminate(signum, _frame):
    """Unwind, so that run_group stops its process group before the lock
    drops."""
    for sig in (signal.SIGTERM, signal.SIGHUP):
        signal.signal(sig, signal.SIG_IGN)
    raise SystemExit(128 + signum)


def run_group(cmd: list, timeout=None, check=False, **kwargs):
    """subprocess.run with captured text output, for a command that writes
    build files: on a timeout, interrupt or termination the whole process
    group (the tool and every engine it started) is stopped before this
    returns or unwinds, so no writer outlives the caller's build lock."""
    restore = []
    if threading.current_thread() is threading.main_thread():
        restore = [s for s in (signal.SIGTERM, signal.SIGHUP)
                   if signal.getsignal(s) == signal.SIG_DFL]
    for sig in restore:
        signal.signal(sig, terminate)
    try:
        with subprocess.Popen(cmd, start_new_session=True, stdout=subprocess.PIPE,
                              stderr=subprocess.PIPE, text=True, **kwargs) as proc:
            try:
                stdout, stderr = proc.communicate(timeout=timeout)
            except BaseException:
                stop_process_group(proc)
                raise
    finally:
        for sig in restore:
            if signal.getsignal(sig) == terminate:
                signal.signal(sig, signal.SIG_DFL)
    if check and proc.returncode:
        raise subprocess.CalledProcessError(proc.returncode, cmd, stdout, stderr)
    return subprocess.CompletedProcess(cmd, proc.returncode, stdout, stderr)


def run(cmd: list, env: dict, cwd=REPO, timeout=KLT_TIMEOUT_S):
    """-> (report | None, exit | None, why-not)."""
    try:
        proc = run_group(cmd, cwd=str(cwd), env=env, timeout=timeout)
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


def pdk_libs(klt: Path, env: dict) -> Path:
    """Use the asset path resolved by KLT for either PDK_ROOT layout."""
    cmd = [str(klt), "pdk", "find", "--pdk", PDK_VARIANT, "--format", "json"]
    found, code, why = run(cmd, env)
    if found is None or code != 0:
        raise ValueError(why or f"PDK lookup exited with status {code}")
    assets = found.get("assets")
    libs_ref = assets.get("libs_ref") if isinstance(assets, dict) else None
    if not isinstance(libs_ref, str) or not libs_ref:
        raise ValueError("KLT did not resolve the libs_ref asset")
    return Path(libs_ref) / LIB


def versions(klt: Path) -> dict:
    out = {"klt": subprocess.run([str(klt), "--version"], capture_output=True,
                                 text=True).stdout.strip()}
    for tool, flag in (("yosys", "-V"), ("openroad", "-version"),
                       ("iverilog", "-V")):
        proc = subprocess.run([tool, flag], capture_output=True, text=True)
        out[tool] = (proc.stdout + proc.stderr).strip().splitlines()[0][:160]
    return out


def sta_version_reasons(reading: dict, run_openroad: str) -> list:
    """klt's per-reading STA `engine_version` is optional; one that is
    present must be the run's own OpenROAD."""
    got = reading.get("engine_version")
    if got is None or got == run_openroad.removeprefix("OpenROAD "):
        return []
    return [f"STA names engine {got}, not the run's {run_openroad}"]


def drop_sta_version(reading: dict, run_openroad: str) -> None:
    """For comparison across runs: a missing, null or matching reading says
    what the compared run-level version says.  Any other one stays."""
    if not sta_version_reasons(reading, run_openroad):
        reading.pop("engine_version", None)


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
    request = json.loads((REPO / "flow/request-synth-cpu.json").read_text())
    request.update(sources=[os.path.relpath(Path(p), outdir.parent)
                            for p in sources],
                   hdl_toplevel=top, outputs={"dir": outdir.name})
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


def compact(cones: list, pins: dict | None = None) -> list:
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
        if pins and c["output"] in pins:
            e["register"] = pins[c["output"]]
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
def fv_request(path: Path, core: Path, smap: Path | None, pdk: Path, *,
               module: str = "test_cpu", search: Path | None = None,
               traces: Path | None = None) -> Path:
    """The one klt functional-verification request writer, for the mapped
    CPU suites here and every simulation in flow/flow_compare.py: the
    core (RTL or mapped netlist) in rtl/adderless_cpu.v's wrapper through
    verification/tb_cpu.v with the PDK's functional cell models, `module`
    from `search`, the state map when the core is mapped, and the
    directory the agreement module writes its traces to."""
    rel = lambda q: os.path.relpath(q, path.parent)  # noqa: E731
    doc = {"sources": [rel(core), rel(REPO / "rtl/adderless_cpu.v"),
                       rel(REPO / "verification/tb_cpu.v"),
                       rel(pdk / "primitives.v"), rel(pdk / f"{LIB}.v")],
           "hdl_toplevel": "tb_cpu", "engine": "icarus",
           "testbench": {"module": module,
                         "search_path": rel(search if search is not None
                                            else REPO / "verification")},
           "options": {"random_seed": 1, "defines": {"FUNCTIONAL": None}},
           "env": {}}
    if smap is not None:
        doc["env"]["ADDERLESS_STATE_MAP"] = str(smap)
    if traces is not None:
        doc["env"]["ADDERLESS_TRACE_DIR"] = str(traces)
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
               models_sha: dict, map_from_sha: str,
               env_scrub=None) -> dict:
    out = copy.deepcopy(report)
    env = out.get("environment", {})
    for k in ("results_xml", "test_log", "build_log"):
        env.pop(k, None)
    env["env"] = {"ADDERLESS_STATE_MAP": "<build>/state map",
                  **(env_scrub or {})}
    for t in out.get("tests", []):
        t.pop("real_time_s", None)
        # pytest's assertion text names the function's address
        if t.get("error_message"):
            t["error_message"] = re.sub(r"at 0x[0-9a-fA-F]+", "at <address>",
                                        t["error_message"])
    out["provenance"] = {
        "claim": claim, "netlist_sha256": netlist_sha,
        "state_map_sha256": state_map_sha,
        "state_map_derived_from_netlist_sha256": map_from_sha,
        "request_sha256": request_sha,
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


# ---------------------------------------------------------- mapped agreement
AGREEMENT_MODULE = "test_agreement"


def agreement_verdict(report: dict, trace_dir: Path, control: bool,
                      runner) -> tuple:
    """The DR-0005 rule on a mapped core.  Golden: every test passes and
    the core's traces agree with the simulator's and reproduce the
    committed RTL ones.  Control: tools/agreement.py's named tests fail
    on a comparator report (its missed_named_tests, the check its
    control_verdict runs).  -> (status, reasons, rows compared); the
    module ran `runner.MUST_FAIL` tests."""
    from agreement import suite, traces
    tests = {t["name"].removeprefix(AGREEMENT_MODULE + "."): t
             for t in report.get("tests", [])}
    programs = list(runner.LOADED.programs)
    if len(tests) != len(programs) + 2:
        return "BLOCKED", [f"{len(tests)} agreement tests ran; report "
                           f"status {report.get('status')}"], 0
    if not control:
        bad = [n for n, t in tests.items() if t["status"] != "passed"]
        if report.get("status") != "pass" or bad:
            return "FAIL", [f"agreement tests failed: {bad}"], 0
    else:
        missed = runner.missed_named_tests(tests)
        if missed:
            return "FAIL", [f"mutant did not fail on a trace mismatch: "
                            f"{missed}"], 0
    if control:
        # The mutant's traces must not reproduce the committed ones; what
        # has to be shown is that the comparator compared rows and caught
        # the shift, so the rows are counted, not verified.
        rows = 0
        for name in programs:
            path = traces.path(trace_dir, name, "rtl")
            if path.exists():
                rows += sum(traces.compared_rows(run)
                            for run in traces.read(path)["runs"])
        if rows == 0:
            return "BLOCKED", ["no trace row was compared"], 0
        failed = [n for n, t in tests.items() if t["status"] == "failed"]
        return "PASS", [f"mutant fails {len(failed)} of {len(tests)} "
                        f"agreement tests: {failed}"], rows
    status, reasons, rows = traces.verify(trace_dir, suite.TRACES, programs)
    # a missing committed reference is no measurement: the flow's BLOCKED
    if status == "NOT_RUN":
        status = "BLOCKED"
    return status, reasons, rows


# --------------------------------------------------------------------- sta
def sdc(load_pf: float, slew_ns: float) -> dict:
    """The DR-0006 core-boundary budgets at CLOCK_NS as klt sta
    constraints.  An output's max delay is T minus the time after the
    launch edge DR-0003/0006 need it valid by; every output holds 1 ns."""
    half, quarter, eighth = CLOCK_NS / 2, CLOCK_NS / 4, CLOCK_NS / 8
    ins = {"prog_data": (1.0, 3 * quarter), "data_i": (half, 3 * quarter),
           "irq": (0.0, half), "rst_n": (half, half)}
    # valid_at: when after the launch edge DR-0003/DR-0006 need the pin
    outs = {"prog_addr": quarter, "select": CLOCK_NS - eighth,
            "strobe": CLOCK_NS - quarter, "data_o": CLOCK_NS - quarter,
            "data_oe": CLOCK_NS - quarter, "ack": eighth, "halt": quarter}
    widths = {"prog_data": 8, "data_i": 8, "prog_addr": 11, "select": 8,
              "strobe": 8, "data_o": 8}
    cons = {"clock_port": "clk", "clock_period_ns": CLOCK_NS,
            "clock_uncertainty_ns": 0.5, "input_transition_ns": slew_ns,
            "output_load_pf": load_pf, "false_path_from": ["irq"],
            "input_delays": {}, "output_delays": {}}
    for name, (lo, hi) in ins.items():
        ports = [f"{name}[{i}]" for i in range(widths[name])] \
            if name in widths else [name]
        for port in ports:
            cons["input_delays"][port] = {"min_ns": lo, "max_ns": hi}
    for name, valid_at in outs.items():
        ports = [f"{name}[{i}]" for i in range(widths[name])] \
            if name in widths else [name]
        for port in ports:
            cons["output_delays"][port] = {"min_ns": -1.0,
                                           "max_ns": CLOCK_NS - valid_at}
    return cons


def sta_request(path: Path, netlist: Path, load_pf: float, slew_ns: float):
    """The DR-0006 core-boundary budgets at CLOCK_NS.  The netlist is
    copied beside the request: klt sta hands OpenROAD a repo-relative
    path but runs it in the request's directory (klayout-tools #11417)."""
    shutil.copyfile(netlist, path.parent / netlist.name)
    doc = {"schema": "klt.sta.request/1", "verilog": netlist.name,
        "hdl_toplevel": "adderless_core",
        "pdk": {"cell_library": LIB, "corners": CORNERS},
        "constraints": sdc(load_pf, slew_ns), "geometry_source":
        "netlist_estimate"}
    dump(path, doc)
    return path


def number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) \
        and math.isfinite(value)


def sta_verdict(report: dict) -> tuple:
    """Require setup, hold (klt's, and again with the clock slew) and
    falling data_oe at every view.  Missing
    measurements block the run.  Measured misses are recorded failures."""
    missing, misses = [], []
    if report.get("status") != "ok":
        missing.append(f"status {report.get('status')!r}")
    corners = report.get("corners") or []
    got = [c.get("corner") for c in corners]
    if sorted(map(str, got)) != sorted(CORNERS):
        missing.append(f"views returned {got}, not the five requested")

    for c in corners:
        for key, slack in (("worst_setup_path", "worst_slack_ns"),
                           ("worst_hold_path", "worst_hold_slack_ns"),
                           ("clock_slew_setup_path", None),
                           ("clock_slew_hold_path", None),
                           ("data_oe_release_path", None)):
            path = c.get(key) or {}
            value = c.get(slack) if slack else path.get("slack_ns")
            if not number(value) or path.get("status") != "ok" or \
                    not number(path.get("slack_ns")) or \
                    not path.get("startpoint") or not path.get("endpoint"):
                reason = f"{c.get('corner')}: no {key} measurement"
                if path.get("error"):
                    reason += f": {path['error']}"
                missing.append(reason)
            elif value < 0:
                misses.append(f"{c.get('corner')}: {key} slack "
                              f"{value:.3f} ns")
    status = "BLOCKED" if missing else "FAIL" if misses else "PASS"
    return status, missing + misses


# -------------------------------------------- OpenROAD timing and repair
def timing_script(corner: str, liberty: Path, libs: Path, netlist: Path,
                  cons: dict) -> list:
    """Use the klt STA constraints plus DR-0003's falling-edge deadline.
    klt's per-port delays apply to both transitions, so the separate
    OpenROAD check tightens only the falling max, leaving hold intact."""
    uncertainty = cons["clock_uncertainty_ns"]
    L = [f"# view {corner}",
         f"read_liberty {liberty}",
         f"read_lef {libs / 'techlef' / (LIB + '__nom.tlef')}",
         f"read_lef {libs / 'lef' / (LIB + '.lef')}",
         f"read_verilog {netlist}", "link_design adderless_core",
         "set_cmd_units -time ns -capacitance pF",
         f"create_clock -name clk -period {CLOCK_NS} [get_ports clk]",
         # DR-0006's input slew covers the clock pin; an ideal clock has
         # zero transition unless told otherwise.
         f"set_clock_transition {cons['input_transition_ns']} "
         "[get_clocks clk]",
         f"set_clock_uncertainty -setup {uncertainty} [get_clocks clk]",
         f"set_clock_uncertainty -hold {uncertainty} [get_clocks clk]"]
    for port, d in cons["input_delays"].items():
        L += [f"set_input_delay -min {d['min_ns']} -clock clk "
              f"[get_ports {{{port}}}]",
              f"set_input_delay -max {d['max_ns']} -clock clk "
              f"[get_ports {{{port}}}]"]
    for port, d in cons["output_delays"].items():
        L += [f"set_output_delay -min {d['min_ns']} -clock clk "
              f"[get_ports {{{port}}}]",
              f"set_output_delay -max {d['max_ns']} -clock clk "
              f"[get_ports {{{port}}}]"]
    L += ["set_input_transition "
          f"{cons['input_transition_ns']} [lsearch -inline -all -not "
          "-exact [all_inputs] [get_ports clk]]",
          f"set_load {cons['output_load_pf']} [all_outputs]",
          "set_false_path -from [get_ports irq]",
          f"set_output_delay -max -fall {CLOCK_NS - OUT_RELEASE_NS} "
          "-clock clk [get_ports data_oe]"]
    return L


def run_openroad(script: Path) -> str:
    """Save the log and return a diagnostic if the view could not run."""
    try:
        proc = run_group(["openroad", "-exit", "-no_init", str(script)],
                         cwd=REPO, timeout=KLT_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return f"OpenROAD did not complete within {KLT_TIMEOUT_S}s"
    except OSError as exc:
        return f"cannot run OpenROAD: {exc}"
    log = proc.stdout + "\n" + proc.stderr
    script.with_suffix(".log").write_text(log, encoding="utf-8")
    # OpenSTA can discard malformed Liberty data and still exit zero with
    # numeric timing. Its Liberty diagnostics name the source file and line.
    diagnostic = re.search(
        r"^\[(?:WARNING|ERROR) STA-\d+\] .*\.lib line \d+,.*$", log, re.M)
    if diagnostic:
        return f"OpenROAD Liberty diagnostic: {diagnostic[0]}"
    if proc.returncode:
        return (proc.stderr or proc.stdout)[-400:] or f"exit {proc.returncode}"
    return ""


def worst_check(output: Path, mode: str) -> dict:
    """The worst of the checks OpenROAD reported, one per path group."""
    checks = json.loads(output.read_text())["checks"]
    if not checks or any(c["path_type"] != mode or not number(c["slack"])
                         for c in checks):
        raise ValueError(f"missing or invalid {mode} path timing")
    worst = min(checks, key=lambda c: c["slack"])
    return {"status": "ok", "startpoint": worst["startpoint"],
            "endpoint": worst["endpoint"],
            "slack_ns": round(worst["slack"] * 1e9, 6)}


def release_path(corner: str, netlist: Path, libs: Path, work: Path,
                 load_pf: float, slew_ns: float) -> dict:
    """Measure setup, hold and the latest falling enable on the final
    netlist with the clock slew applied, which `klt sta` cannot express.
    -> the three path readings by their report keys.  OpenSTA emits JSON
    times in seconds, independent of the Tcl command units."""
    script = work / f"release-{corner}.tcl"
    output = script.with_suffix(".json")
    liberty = libs / "lib" / f"{LIB}__{corner}.lib"
    cons = sdc(load_pf, slew_ns)
    lines = timing_script(corner, liberty, libs, netlist, cons)
    deadline = lines.pop()  # setup and hold are read without it
    paths = {mode: work / f"{mode}-{corner}.json" for mode in ("max", "min")}
    lines += [f"report_checks -path_delay {mode} -format json > {path}"
              for mode, path in paths.items()]
    lines += [deadline,
              "report_checks -path_delay max -fall_to [get_ports data_oe] "
              f"-format json > {output}"]
    script.write_text("\n".join(lines) + "\n", encoding="utf-8")
    keys = {"clock_slew_setup_path": "max", "clock_slew_hold_path": "min"}
    for path in (output, *paths.values()):
        path.unlink(missing_ok=True)
    error = run_openroad(script)
    if error:
        return {key: {"status": "error", "error": error}
                for key in (*keys, "data_oe_release_path")}
    out = {}
    for key, mode in keys.items():
        try:
            out[key] = worst_check(paths[mode], mode)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            out[key] = {"status": "error", "error": str(exc)}
    try:
        check, = json.loads(output.read_text())["checks"]
        if check["path_type"] != "max" or check["endpoint"] != "data_oe":
            raise ValueError("expected a max path to data_oe")
        if not all(number(check[field]) for field in
                   ("data_arrival_time", "required_time", "slack")):
            raise ValueError("missing or invalid release timing")
        required = round(check["required_time"] * 1e9, 6)
        if required != OUT_RELEASE_NS - cons["clock_uncertainty_ns"]:
            raise ValueError(f"unexpected data_oe release budget: {required} ns")
        out["data_oe_release_path"] = {"status": "ok", "startpoint": check["startpoint"],
                "endpoint": check["endpoint"], "transition": "fall",
                "arrival_ns": round(check["data_arrival_time"] * 1e9, 6),
                "required_ns": required,
                "slack_ns": round(check["slack"] * 1e9, 9)}
    except (OSError, ValueError, KeyError, TypeError) as exc:
        out["data_oe_release_path"] = {"status": "error", "error": str(exc)}
    return out


def select_timing_view(timing, corner, load, slew, netlist, libs, work, instances):
    """Use the STA electrical view for the select output paths and SDF."""
    tag = f"{corner}-{load}"
    script = work / f"{tag}.tcl"
    raw_sdf = work / f"{tag}.raw.sdf"
    paths_json = work / f"{tag}.json"
    liberty = libs / "lib" / f"{LIB}__{corner}.lib"
    timing.check_characterization(
        liberty.read_text(), {cell for cell, paths in instances.values()
                              if paths})
    lines = timing_script(corner, liberty, libs, netlist, sdc(load, slew))
    lines += [f"write_sdf -digits 5 -no_timestamp -no_version {raw_sdf}",
              "report_checks -path_delay min_max -to [get_ports {select[*]}] "
              f"-format json > {paths_json}"]
    script.write_text("\n".join(lines) + "\n")
    error = run_openroad(script)
    if error:
        raise ValueError(error)
    paths = {}
    for check in json.loads(paths_json.read_text())["checks"]:
        mode, endpoint, slack = check["path_type"], check["endpoint"], check["slack"]
        if mode not in timing.DELAY_MODES or mode in paths or \
                not re.fullmatch(r"select\[[0-7]\]", endpoint) or not number(slack):
            raise ValueError("invalid select output path report")
        paths[mode] = {"startpoint": check["startpoint"], "endpoint": endpoint,
                       "slack_ns": round(slack * 1e9, 6)}
    if paths.keys() != set(timing.DELAY_MODES):
        raise ValueError("missing select output setup or hold path")
    sdf, merged = timing.cell_only_sdf(raw_sdf.read_text(), instances)
    sdf_path = work / f"{tag}.sdf"
    sdf_path.write_text(sdf)
    sims = {mode: timing.simulate(work, sdf_path, mode, KLT_TIMEOUT_S)
            for mode in timing.DELAY_MODES}
    return {"paths": paths, "simulation": sims, "sdf_sha256": sha256(sdf_path),
            "sdf_arcs_merged_into_envelopes": merged}


def select_checks(netlist, pdk, work):
    timing = load_module("select_timing", REPO / "flow/select_timing.py")
    bench = REPO / "verification/tb_select_timing.v"
    work.mkdir(parents=True)
    report = {"netlist_sha256": sha256(netlist), "bench_sha256": sha256(bench),
              "clock_period_ns": CLOCK_NS, "wire_parasitics": "none",
              "views": []}
    try:
        model, pairs, instances = timing.compile_benches(
            bench, netlist, pdk, LIB, work, KLT_TIMEOUT_S)
    except (OSError, ValueError, subprocess.TimeoutExpired) as exc:
        return "BLOCKED", report, [f"select bench: {exc}"]
    report.update(cell_models_sha256=sha256(model),
                  original_cell_models_sha256=sha256(pdk / f"{LIB}.v"),
                  cell_model_fallback_pairs=pairs,
                  mapped_instances=len(instances),
                  timed_instances=sum(1 for _, paths in instances.values() if paths),
                  primitives_sha256=sha256(pdk / "primitives.v"))

    errors, misses = [], []
    for _, load, slew in STA_VIEWS:
        for corner in CORNERS:
            view = {"corner": corner, "load_pf": load, "input_transition_ns": slew}
            report["views"].append(view)
            label = f"{corner} at {load} pF / {slew} ns"
            try:
                view.update(select_timing_view(
                    timing, corner, load, slew, netlist, pdk.parent, work,
                    instances))
            except (OSError, ValueError, KeyError, TypeError,
                    subprocess.TimeoutExpired) as exc:
                errors.append(f"{label}: {exc}")
                continue
            for mode in timing.DELAY_MODES:
                slack = view["paths"][mode]["slack_ns"]
                if slack < 0:
                    misses.append(f"{label}: select {mode} slack {slack:.3f} ns")
                count = view["simulation"][mode]["violations"]
                if count:
                    misses.append(f"{label}: select -T{mode} had {count} violations")
    return ("BLOCKED" if errors else "FAIL" if misses else "PASS",
            report, errors + misses)


def isolate_oe(text: str) -> str:
    """Split the data_oe flip-flop's output into OE_PIN_CHAIN, which drives
    the port alone, and OE_LOAD_CHAIN, which drives the enable's internal
    loads as `oe_state`.  ValueError unless one Q drives data_oe."""
    head, sep, body = text.partition("  wire data_oe;\n")
    if not sep or len(re.findall(r"\.Q\(data_oe\)", body)) != 1:
        raise ValueError("data_oe is not one declared, flip-flop-driven net")
    body, end, tail = body.rpartition("endmodule")
    body = re.sub(r"(?<![\w\\.])data_oe(?![\w\[])", "oe_state", body)
    body = body.replace(".Q(oe_state)", ".Q(oe_q)")
    wires, cells = ["oe_q", "oe_state"], []
    for stem, chain, out in (("oe_pin", OE_PIN_CHAIN, "data_oe"),
                             ("oe_load", OE_LOAD_CHAIN, "oe_state")):
        nets = ["oe_q", *(f"{stem}_n{i}" for i in range(1, len(chain))), out]
        wires += nets[1:-1]
        cells += [f"  {LIB}__{cell} {stem}{i + 1} (\n    .I({nets[i]}),\n"
                  f"    .{'ZN' if 'inv' in cell else 'Z'}({nets[i + 1]})\n  );\n"
                  for i, cell in enumerate(chain)]
    decls = "".join(f"  wire {n};\n" for n in wires)
    return head + sep + decls + body + "".join(cells) + end + tail


def hold_script(path: Path, corner: str, liberty: Path, libs: Path,
                netlist: Path, out: Path) -> Path:
    """Repair at the hold-worst electrical endpoint, then report the
    remaining violators and the worst hold path."""
    L = timing_script(corner, liberty, libs, netlist,
                      sdc(HOLD_LOAD_PF, HOLD_SLEW_NS))
    L += ['puts "=== HOLD BEFORE ==="',
          "report_check_types -min_delay -violators -format end -digits 4"]
    L += ["repair_timing -hold -hold_margin 0.0",
          'puts "=== HOLD AFTER ==="',
          "report_check_types -min_delay -violators -format end -digits 4",
          "report_checks -path_delay min -format full_clock_expanded "
          "-fields {slew cap} -group_count 1 -endpoint_count 1 -digits 4",
          f"write_verilog {out}"]
    path.write_text("\n".join(L) + "\n", encoding="utf-8")
    return path


def hold_violators(log: str, section: str) -> list:
    """The endpoints OpenROAD listed as hold violators under a
    === HOLD <section> === marker, as 'endpoint (slack)'."""
    m = re.search(rf"=== HOLD {section} ===\n(.*?)(?====|\Z)", log, re.S)
    if not m:
        return []
    row = re.compile(r"^(\S+)(?: \((?:output|gf180mcu\S+)\))?\s+[\d.]+\s+"
                     r"[\d.]+\s+(-[\d.]+) \(VIOLATED\)", re.M)
    return [f"{mm[1]} ({mm[2]})" for mm in row.finditer(m.group(1))]


def hold_view(corner: str, netlist: Path, libs: Path, out: Path) -> dict:
    """One `repair_timing -hold` run at one view.  Return the readings
    or an error when the view produced no repaired netlist."""
    script = hold_script(out.with_suffix(".tcl"), corner,
                         libs / "lib" / f"{LIB}__{corner}.lib", libs,
                         netlist, out)
    error = run_openroad(script)
    if error:
        return {"error": error}
    log = script.with_suffix(".log").read_text()
    if not out.exists() or "=== HOLD AFTER ===" not in log:
        return {"error": "missing repaired netlist or hold report"}
    found = re.search(r"Found (\d+) endpoints with hold violations", log)
    inserted = re.search(r"Inserted (\d+) hold buffers", log)
    buffers = int(inserted[1]) if inserted else (
        0 if "No hold violations found" in log else None)
    area = re.search(r"^\s*final\s*\|[^|]*\|[^|]*\|[^|]*\|\s*([+-][\d.]+%)",
                     log, re.M)
    worst = None
    tail = log[log.index("=== HOLD AFTER ==="):]
    for block in re.split(r"(?=Startpoint: )", tail):
        if "Path Group: clk" in block:
            m = re.search(r"^\s*(-?[\d.]+)\s+slack \((?:MET|VIOLATED)\)",
                          block, re.M)
            if m:
                worst = min(worst, float(m[1])) if worst is not None \
                    else float(m[1])
    before, after = hold_violators(log, "BEFORE"), hold_violators(log, "AFTER")
    return {"corner": corner, "load_pf": HOLD_LOAD_PF,
            "input_transition_ns": HOLD_SLEW_NS,
            "violating_endpoints_before": len(before),
            "violating_endpoints_after": len(after),
            "worst_before": before[:3], "remaining_after": after[:20],
            "hold_buffers_inserted": buffers,
            "endpoints_openroad_found": int(found[1]) if found else None,
            "area_delta": area[1] if area else None,
            "worst_hold_slack_after_ns": worst}


def hold_repair(na, netlist: Path, libs: Path, work: Path) -> dict:
    """`repair_timing -hold` at every view, worst first, each run reading
    the previous netlist.  -> the final netlist, its sha256, the cells it
    added and each view's readings, with `reasons` for every view that
    did not run (then there is no final netlist) and every view that
    still reports a hold violator after its repair."""
    work.mkdir(parents=True, exist_ok=True)
    cur, views, reasons = work / "isolated.v", [], []
    try:
        cur.write_text(isolate_oe(netlist.read_text()), encoding="utf-8")
    except ValueError as exc:
        return {"status": "BLOCKED", "netlist": None, "sha": None,
                "synth_sha": sha256(netlist), "views": [], "cells_added": None,
                "reasons": [str(exc)]}
    for corner in HOLD_ORDER:
        out = work / f"repaired-{corner}.v"
        v = hold_view(corner, cur, libs, out)
        if "error" in v:
            reasons.append(f"{corner}: {v['error']}")
            break
        views.append(v)
        cur = out
        if v["violating_endpoints_after"]:
            reasons.append(f"{corner}: {v['violating_endpoints_after']} hold "
                           "violators remain after repair")
    if len(views) < len(HOLD_ORDER):
        return {"status": "BLOCKED", "netlist": None, "sha": None,
                "synth_sha": sha256(netlist),
                "views": views, "cells_added": None, "reasons": reasons}
    final = work / "adderless_core_hold.v"
    shutil.copyfile(cur, final)
    before = cell_counts(na, netlist.read_text())
    after = cell_counts(na, final.read_text())
    added = {c: n - before.get(c, 0) for c, n in after.items()
             if n > before.get(c, 0)}
    return {"status": "FAIL" if reasons else "PASS",
            "netlist": final, "sha": sha256(final),
            "synth_sha": sha256(netlist), "views": views,
            "cells_added": added, "reasons": reasons}


def worse(a: str, b: str) -> str:
    """The worse of two statuses (BLOCKED > FAIL > PASS)."""
    return a if RANK[a] >= RANK[b] else b


LOCK_REL = Path(".cpu-build.lock")


def build_lock():
    """Exclusive lock on the CPU synthesis and hold-repair directories under
    flow/build/, shared with flow_physical.py.  Held until closed.  The lock
    file is outside every directory a flow or `make clean` removes: unlinking
    a held lock would let a second holder in."""
    handle = (REPO / LOCK_REL).open("a")
    fcntl.flock(handle, fcntl.LOCK_EX)
    return handle


def cell_counts(na, text: str) -> dict:
    """Instance count by cell type of a mapped netlist."""
    top = na.Parser(text).modules()["adderless_core"]
    out = {}
    for cell, inst, pins in top.instances:
        out[cell] = out.get(cell, 0) + 1
    return out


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
    agr = load_module("agreement_runner", REPO / "tools/agreement.py")
    from agreement import traces as atraces
    try:
        pdk = pdk_libs(klt, env) / "verilog"
        models = {n: sha256(pdk / n) for n in ("primitives.v", f"{LIB}.v")}
    except (ValueError, OSError) as exc:
        print(f"BLOCKED: PDK discovery failed: {exc}")
        return EXIT["BLOCKED"]
    lock = build_lock()  # noqa: F841 -- held until main returns
    shutil.rmtree(REPO / BUILD_REL / "synth-cpu", ignore_errors=True)
    shutil.rmtree(REPO / WORK, ignore_errors=True)
    (REPO / WORK).mkdir(parents=True)
    vers = versions(klt)
    print("toolchain: " + json.dumps(vers))
    records, files, published = {}, {}, {}

    def record(step, status, report=None, reasons=(), cmd=None, extra=None):
        records[step] = finish(block(step, cmd or [], vers, extra), status,
                               report, reasons)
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
        files["synth_netlist"], files["log"] = netlist, log
        files["synth_sha"] = summary["netlist_sha256"]

        # hold repair of the synthesized netlist (module docstring)
        hr = hold_repair(na, netlist, pdk.parent, REPO / WORK / "hold")
        record("hold", hr["status"], {
            "synth_netlist_sha256": hr["synth_sha"],
            "netlist_sha256": hr["sha"], "cells_added": hr["cells_added"],
            "data_oe_pin_chain": OE_PIN_CHAIN,
            "data_oe_load_chain": OE_LOAD_CHAIN,
            "data_oe_release_deadline_ns": OUT_RELEASE_NS,
            "views": hr["views"],
            "constraints": sdc(HOLD_LOAD_PF, HOLD_SLEW_NS),
            "placement": "none", "wire_parasitics": "none",
            "engine": "openroad repair_timing -hold -hold_margin 0.0"},
            hr["reasons"])
        if hr["netlist"] is not None:
            files["netlist"], files["sha"] = hr["netlist"], hr["sha"]

    def netlist_of(step):
        return records[step]["flow"]["verdict"] != "BLOCKED"

    # elaborate + noadder + control (the hold-repaired netlist)
    if netlist_of("synth") and netlist_of("hold"):
        netlist, log = files["netlist"], files["log"]
        elab = REPO / WORK / "elab.json"
        proc = run_group(
            ["yosys", "-q", "-p", f"read_verilog {RTL[0]}; hierarchy -top "
             f"adderless_core; proc; write_json {elab}"], cwd=REPO)
        if proc.returncode or not elab.exists():
            record("elaborate", "BLOCKED", reasons=[proc.stderr[-300:]])
        else:
            record("elaborate", "PASS", {"elaborated_sha256": sha256(elab),
                                          "yosys": vers["yosys"]})
            out = REPO / WORK / "no-adder-cpu.json"
            result = noadder(na, netlist, elab, out)
            status, reasons, rep = noadder_verdict(result)
            pins = {}
            try:
                pins = register_pins(state_map(
                    na, files["synth_netlist"].read_text(),
                    log.read_text()))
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
                "cones": compact(rep["cones"], pins), "premapping": rep["premapping"],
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
                    run_group(["yosys", "-q", "-p",
                               f"read_verilog {ctl_rtl.name}; hierarchy -top "
                               "adderless_core; proc; write_json "
                               f"{celab}"], cwd=ctl_dir, check=True)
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
    for step, defines, claim, aclaim in (
            ("sim", {}, "the mapped CPU core passes the directed tests of "
             "verification/test_cpu.py under Icarus at zero delay with the "
             "PDK's functional cell models, inside the RTL tri-state wrapper",
             "the DR-0005 agreement suite on the hold-repaired mapped CPU "
             "core: the assembler, the simulator and the mapped core agree "
             "cycle for cycle on every program of verification/agreement/"
             "suite.json, and the core's traces reproduce the committed "
             "RTL traces (verification/agreement/traces/)"),
            ("sim_control", {"ADDERLESS_MUTATE": None},
             "negative control: the mapped ADDERLESS_MUTATE core (taken "
             "conditional branch one cycle short) fails the branch cycle "
             "tables of the same suite",
             "negative control: the mapped ADDERLESS_MUTATE core fails every "
             "agreement program that takes a conditional branch, each on a "
             "comparator report naming the cycle")):
        if not netlist_of("synth") or not netlist_of("hold"):
            record(step, "BLOCKED", reasons=["not reached: synthesis or hold "
                                             "repair BLOCKED"])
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
        # the state map names the netlist as synthesized; the simulation
        # reads its hold repair, the same repair the golden netlist had
        rep = hold_repair(na, s["netlist"], pdk_models.parent, sdir / "hold")
        if rep["netlist"] is None:
            record(step, "BLOCKED", reasons=["hold repair: " + "; ".join(
                rep["reasons"])], cmd=s["cmd"])
            continue
        req = fv_request(sdir / "request.json", rep["netlist"], smap_path,
                         pdk_models)
        cmd = [str(klt), "functional-verification", str(req), "--outdir",
               str(sdir / "run"), "--format", "json"]
        report, code, why = run(cmd, env)
        if report is None:
            record(step, "BLOCKED", reasons=[why], cmd=cmd)
            continue
        rec = sim_record(report, vers["klt"], claim, defines, rep["sha"],
                         sha256(smap_path), request_identity(req, pdk_models),
                         models, s["sha"])
        status, reasons, _ = sim_verdict(rec, step == "sim_control")
        if step == "sim" and status == "PASS" and rep["sha"] != files["sha"]:
            status, reasons = "FAIL", ["simulated netlist is not the "
                                        "hold-repaired synthesized one "
                                        "(sha256 differs)"]

        # the DR-0005 agreement suite on the same netlist and state map
        # (module docstring, "Mapped agreement")
        tdir = sdir / "agreement-traces"
        shutil.rmtree(tdir, ignore_errors=True)
        for program in agr.LOADED.programs.values():
            atraces.write(tdir, program.name, "sim",
                          atraces.sim_records(program))
        areq = fv_request(sdir / "request-agreement.json", rep["netlist"],
                          smap_path, pdk_models, module=AGREEMENT_MODULE,
                          traces=tdir)
        acmd = [str(klt), "functional-verification", str(areq), "--outdir",
                str(sdir / "run-agreement"), "--format", "json"]
        areport, code, awhy = run(acmd, env)
        if areport is None:
            record(step, "BLOCKED", reasons=[f"agreement suite: {awhy}"],
                   cmd=acmd)
            continue
        arec = sim_record(
            areport, vers["klt"], aclaim, defines, rep["sha"],
            sha256(smap_path), request_identity(areq, pdk_models), models,
            s["sha"], {"ADDERLESS_TRACE_DIR": "<build>/agreement-traces"})
        astatus, areasons, arows = agreement_verdict(
            areport, tdir, step == "sim_control", agr)
        arec = json.loads(json.dumps(arec).replace(str(REPO) + "/", ""))
        status = worse(status, astatus)
        reasons = reasons + areasons
        rec = json.loads(json.dumps(rec).replace(str(REPO) + "/", ""))
        name = "cpu-mapped.json" if step == "sim" else "cpu-mapped-control.json"
        aname = ("cpu-mapped-agreement.json" if step == "sim" else
                 "cpu-mapped-agreement-control.json")
        if status != "BLOCKED":
            published[step] = (VEVID / name, rec)
            published[step + "_agreement"] = (VEVID / aname, arec)
        extra = {"state_map_sha256": sha256(smap_path),
                 "state_map_from_netlist_sha256": s["sha"],
                 "hold_repair": {"views": [v["corner"] for v in rep["views"]],
                                "cells_added": rep["cells_added"],
                                "remaining_violators": rep["reasons"]},
                 "state_register_one_hot": smap["state"]["one_hot"],
                 "unmapped_flops": smap["unmapped"], "request": json.loads(
                     json.dumps(s["request"])),
                 "mapped_agreement": {"evidence": aname,
                                      "tests": len(areport.get("tests", [])),
                                      "rows_compared": arows}}
        record(step, status, rec, reasons, cmd, extra)
        if args.write:
            VEVID.mkdir(parents=True, exist_ok=True)
            # a golden FAIL is recorded like the directed suite's; a control
            # is recorded only when it is a verdict (PASS)
            keep = status == "PASS" or (step == "sim" and status == "FAIL")
            for target, doc in ((VEVID / name, rec), (VEVID / aname, arec)):
                if keep:
                    target.write_text(json.dumps(doc, indent=1, sort_keys=True)
                                      + "\n")
                    print(f"WROTE {target.relative_to(REPO)} verdict={status}")

    # five-view timing estimates of the hold-repaired netlist, both
    # electrical endpoints
    if netlist_of("synth") and netlist_of("hold"):
        for label, load, slew in STA_VIEWS:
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
                if corner.get("corner") in CORNERS:
                    corner.update(release_path(
                        corner["corner"], files["netlist"], pdk.parent,
                        sdir, load, slew))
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
                "data_oe_release_deadline_ns": OUT_RELEASE_NS,
                "clock_period_ns": CLOCK_NS, "geometry_source":
                "netlist_estimate", "netlist_sha256": files["sha"],
                "synth_netlist_sha256": files["synth_sha"],
                "corners": CORNERS}
            status, reasons = sta_verdict(report)
            foreign = sta_version_reasons(report, vers["openroad"])
            if foreign:
                status, reasons = "BLOCKED", [*reasons, *foreign]
            record("sta-" + label, status, report, reasons, cmd)

    if netlist_of("synth") and netlist_of("hold"):
        status, report, reasons = select_checks(
            files["netlist"], pdk, REPO / WORK / "select-timing")
        record("select-timing", status, report, reasons)

    if args.write:
        write_evidence(records)
        rank = worst(records)
        print(f"flow-cpu: {[k for k, v in RANK.items() if v == rank][0]}")
        return rank
    return check(records, published)


def worst(records: dict) -> int:
    """The rank of the worst record verdict, BLOCKED for an empty run."""
    return max((RANK[rec["flow"]["verdict"]] for rec in records.values()),
               default=2)


def write_evidence(records: dict) -> None:
    """Write each step's record.  A blocked run is no result: its record
    goes to the build directory and the committed evidence stands."""
    for step, rec in records.items():
        blocked = rec["flow"]["verdict"] == "BLOCKED"
        path = (REPO / WORK / f"blocked-{step}.json") if blocked \
            else EVID / f"cpu-{step}.json"
        dump(path, scrub_step(rec))
        print(f"WROTE {path.relative_to(REPO)} verdict={rec['flow']['verdict']}")


def scrub_step(rec: dict) -> dict:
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


def comparable(record: dict) -> dict:
    """What check mode compares.  The PDK's installation time changes on a
    reinstall of the same files; its revision and hashes stay."""
    out = json.loads(json.dumps(record))
    drop(out, ["pdk", "install", "synced"])
    openroad = (out.get("flow") or {}).get("tool_versions", {}).get("openroad")
    if openroad:
        drop_sta_version(out, openroad)
    return out


def check(records: dict, published: dict) -> int:
    """Check mode: the committed evidence must reproduce, and an unmet
    gate is still a failure whatever the evidence says."""
    rank = worst(records)
    pairs = [(step, EVID / f"cpu-{step}.json", scrub_step(rec))
             for step, rec in records.items()
             if rec["flow"]["verdict"] != "BLOCKED"]
    pairs += [(step, path, rec) for step, (path, rec) in published.items()]
    for step, path, fresh in pairs:
        if not path.exists():
            print(f"BLOCKED: no committed evidence at {path.relative_to(REPO)}")
            return 2
        committed = json.loads(path.read_text())
        diffs = diff_paths(comparable(committed), comparable(fresh))
        if diffs:
            rank = max(rank, 1)
            print(f"{step}: committed evidence FAILS to reproduce at "
                  + ", ".join(diffs[:8]))
    print("flow-cpu: " + ["PASS", "FAIL", "BLOCKED"][rank])
    return rank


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

"""Equivalence proof of the mapped, hold-repaired CPU core against its RTL
(issue #109).  Standard library only; `prove` runs `yosys`.

Both designs are elaborated to Yosys JSON and every state element is cut:
its stored value becomes a free input of the module, and its next value,
clock, asynchronous control and latch enable become outputs.  The value
the rest of the logic reads (the *effective* value) keeps the element's
asynchronous behaviour: a flip-flop reads its reset value while its
reset or set pin is active, and a latch reads D while its enable is high.
A miter then relates the two sides through the state map and states one
proof obligation per point; each is one `sat -prove` call.

Gate semantics come from the PDK's own functional Verilog for the
combinational cells.  The four sequential cells are UDP based, which
Yosys cannot read, so their semantics are written here (SEQUENTIAL) and
accepted only while the PDK's functional module body is the expected one.
"""

from __future__ import annotations

import hashlib
import json
import re
import subprocess
from pathlib import Path

LIB = "gf180mcu_fd_sc_mcu7t5v0"
TOP = "adderless_core"
SHARED = ["clk", "rst_n", "prog_data", "data_i", "irq"]
STATE_COUNT = 12
SAT_TIMEOUT_S = 120
# The UDP tables SEQUENTIAL's semantics were read from (primitives.v of
# open_pdks f6eeac7d): another file is an unsupported model.
PRIMITIVES_SHA256 = "ccc0f447f71ce35c635e08d49eb0ed77aa2ec91cf31d8e3e45a246114d3cae92"
GROUP = 64  # points per first-pass SAT call
EXIT = {"PASS": 0, "FAIL": 1, "BLOCKED": 2}
CATEGORIES = ("output", "next_state", "fsm_next", "latch_next",
              "latch_enable", "reset", "clock", "async_control", "fsm_valid")
CONTROLS = ("mutant", "substitution")

# cell -> (kind, async pin (active low), forced value, functional body)
SEQUENTIAL = {
    f"{LIB}__dffq_1": (
        "ff", None, None,
        ["not MGM_BG_0(MGM_D0,D)",
         f"{LIB}__udp_n_iq_ff(IQ1,1'b0,1'b0,CLK,MGM_D0,notifier)",
         "not MGM_BG_1(Q,IQ1)"]),
    f"{LIB}__dffrnq_1": (
        "ff", "RN", 0,
        ["not MGM_BG_0(MGM_P0,RN)", "not MGM_BG_1(MGM_D0,D)",
         f"{LIB}__udp_n_iq_ff(IQ1,1'b0,MGM_P0,CLK,MGM_D0,notifier)",
         "not MGM_BG_2(Q,IQ1)"]),
    f"{LIB}__dffsnq_1": (
        "ff", "SETN", 1,
        ["not MGM_BG_0(MGM_C0,SETN)", "not MGM_BG_1(MGM_D0,D)",
         f"{LIB}__udp_n_iq_ff(IQ1,MGM_C0,1'b0,CLK,MGM_D0,notifier)",
         "not MGM_BG_2(Q,IQ1)"]),
    f"{LIB}__latq_1": (
        "latch", None, None,
        ["not MGM_BG_0(MGM_D0,D)",
         f"{LIB}__udp_n_iq_latch(IQ1,1'b0,1'b0,E,MGM_D0,notifier)",
         "not MGM_BG_1(Q,IQ1)"]),
}


# cell -> the statements of its PDK wrapper module: the proof replaces the
# whole wrapper with a black box, so its ports and the connections to the
# `_func` body have to be the reviewed ones too.
WRAPPERS = {
    f"{LIB}__{name}_1": [
        f"module {LIB}__{name}_1({ports})", f"input {inputs}", "output Q",
        "reg notifier",
        f"{LIB}__{name}_func {LIB}__{name}_inst("
        + ",".join(f".{p}({p})" for p in (*ports.split(","), "notifier"))
        + ")"]
    for name, ports, inputs in (
        ("dffq", "CLK,D,Q", "CLK,D"),
        ("dffrnq", "CLK,D,RN,Q", "CLK,D,RN"),
        ("dffsnq", "CLK,D,SETN,Q", "CLK,D,SETN"),
        ("latq", "E,D,Q", "D,E"))
}


class Blocked(Exception):
    """The proof could not be set up or run: never a pass."""


def statements(module: str) -> list:
    """A module's `;` separated statements with whitespace normalised."""
    out = [re.sub(r"\s*([(),])\s*", r"\1", " ".join(s.split()))
           for s in module.split(";")]
    return [s for s in out if s and s != "endmodule"]


def check_sequential_models(models: str, cells) -> None:
    """Each used sequential cell's PDK wrapper and functional body are the
    ones whose semantics SEQUENTIAL encodes."""
    text = preprocess(models, {"FUNCTIONAL"})
    for cell in sorted(cells):
        base = re.sub(r"_\d+$", "", cell) + "_func"
        if statements(module_text(text, cell)) != WRAPPERS[cell]:
            raise Blocked(f"unsupported cell model: {cell} is not the "
                          "expected wrapper")
        body = [s for s in statements(module_text(text, base))[1:]
                if not s.startswith(("input ", "output ", "inout "))]
        if body != SEQUENTIAL[cell][3]:
            raise Blocked(f"unsupported cell model: {cell} is not the "
                          "expected functional body")


GATES = {"and", "nand", "or", "nor", "xor", "xnor", "buf", "not"}


def preprocess(text: str, defines: set) -> str:
    """`ifdef / `ifndef / `else / `endif, and comments removed."""
    out, live = [], [True]
    for line in re.sub(r"//[^\n]*", "", text).splitlines():
        word = line.split()
        key = word[0] if word else ""
        if key in ("`ifdef", "`ifndef"):
            live.append((word[1] in defines) == (key == "`ifdef"))
        elif key == "`else":
            live[-1] = not live[-1]
        elif key == "`endif":
            live.pop()
        elif all(live):
            out.append(line)
    return "\n".join(out)


def module_text(text: str, name: str) -> str:
    found = re.search(rf"^module {name}\(.*?^endmodule", text, re.S | re.M)
    if not found:
        raise Blocked(f"unsupported cell: no functional model for {name}")
    return found.group(0) + "\n"


def combinational_model(models: str, cell: str) -> str:
    """The PDK's functional modules of one combinational cell: the wrapper
    and the `_func` body, which may hold only gate primitives."""
    text = preprocess(models, {"FUNCTIONAL"})
    base = re.sub(r"_\d+$", "", cell) + "_func"
    wrapper, body = module_text(text, cell), module_text(text, base)
    for statement in body.split(";")[1:]:
        words = statement.split()
        if words and words[0] not in GATES | {"input", "output", "wire",
                                              "endmodule"} \
                and not re.fullmatch(r"\s*assign\s+\w+\s*=\s*1'b[01]\s*",
                                     statement):
            raise Blocked(f"unsupported cell: {cell} holds {words[0]}")
    return wrapper + ("" if body in wrapper else body)


def yosys(script: str, cwd: Path, log: Path, timeout: int = 3600) -> str:
    path = log.with_suffix(".ys")
    path.write_text(script, encoding="utf-8")
    try:
        proc = subprocess.run(["yosys", "-s", path.name], cwd=cwd,
                              capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Blocked(f"yosys did not run: {exc}") from exc
    log.write_text(proc.stdout + proc.stderr, encoding="utf-8")
    if proc.returncode:
        raise Blocked(f"yosys exit {proc.returncode}: "
                      + (proc.stderr or proc.stdout)[-400:])
    return proc.stdout


def module_of(path: Path, name: str) -> dict:
    return json.loads(path.read_text())["modules"][name]


def elaborate_rtl(rtl: Path, work: Path) -> dict:
    """The unmutated RTL (no defines), with no state recoding."""
    work.mkdir(parents=True, exist_ok=True)
    yosys(f"read_verilog {rtl.resolve()}\n"
          f"hierarchy -check -top {TOP}\nproc\nflatten\nmemory\n"
          "opt_clean\nwrite_json rtl.json\n", work, work / "rtl.log")
    return module_of(work / "rtl.json", TOP)


def elaborate_gate(netlist: Path, models: Path, work: Path) -> dict:
    """The mapped netlist with the PDK's functional combinational cells;
    sequential cells stay as black boxes.  A cell with neither fails
    `hierarchy -check`."""
    work.mkdir(parents=True, exist_ok=True)
    text = netlist.read_text()
    used = set(re.findall(rf"^\s*({LIB}__\w+)\s", text, re.M))
    seq = used & set(SEQUENTIAL)
    check_sequential_models(models.read_text(), seq)
    boxes = []
    for cell in sorted(seq):
        kind, pin, _, _ = SEQUENTIAL[cell]
        ins = ["E", "D"] if kind == "latch" else ["CLK", "D"]
        ins += [pin] if pin else []
        boxes.append(f"(* blackbox *) module {cell}({', '.join(ins)}, Q);\n"
                     f"input {', '.join(ins)};\noutput Q;\nendmodule\n")
    cells = models.read_text()
    found = {}
    for cell in sorted(used - seq):
        for part in re.findall(r"^module .*?^endmodule\n",
                               combinational_model(cells, cell), re.S | re.M):
            found[part.split("(")[0]] = part
    source = "".join(boxes) + "".join(found.values())
    (work / "cells.v").write_text(source, encoding="utf-8")
    yosys("read_verilog cells.v\n"
          f"read_verilog {netlist.resolve()}\n"
          f"hierarchy -check -top {TOP}\nflatten\nopt_clean\n"
          "write_json gate.json\n", work, work / "gate.log")
    return module_of(work / "gate.json", TOP)


def interface(module: dict) -> dict:
    """port -> (direction, width, first index, ascending)."""
    return {n: (p["direction"], len(p["bits"]), p.get("offset", 0),
                p.get("upto", 0)) for n, p in module["ports"].items()}


def check_interfaces(rtl: dict, netlist: dict, what: str) -> None:
    """The miter takes its port widths from the RTL, and Yosys silently
    resizes a mismatched connection, so require identical interfaces."""
    want, got = interface(rtl), interface(netlist)
    differs = sorted(n for n in set(want) | set(got)
                     if want.get(n) != got.get(n))
    if differs:
        raise Blocked(f"the {what} netlist's ports differ from the RTL's: "
                      + ", ".join(differs))


def public_names(module: dict) -> dict:
    """net id -> [(name, index)] over the module's public names."""
    out = {}
    for name, net in module["netnames"].items():
        if name.startswith("$"):
            continue
        for i, bit in enumerate(net["bits"]):
            out.setdefault(bit, []).append((name, i))
    return out


def gate_elements(module: dict) -> list:
    out = []
    for inst, cell in module["cells"].items():
        if cell["type"] not in SEQUENTIAL:
            if not cell["type"].startswith("$"):
                raise Blocked(f"unsupported cell {cell['type']}")
            continue
        kind, pin, value, _ = SEQUENTIAL[cell["type"]]
        c = cell["connections"]
        el = {"id": inst, "kind": kind, "cell": inst, "q": c["Q"][0],
              "d": c["D"][0]}
        if kind == "latch":
            el["en"] = c["E"][0]
        else:
            el["clk"] = c["CLK"][0]
            if pin:
                el["arst"] = (c[pin][0], 0, value)
        out.append(el)
    return out


def rtl_elements(module: dict, registers: set) -> list:
    """One element per RTL register bit, named `reg[i]`."""
    names = public_names(module)
    out = []
    for key, cell in module["cells"].items():
        kind = cell["type"]
        if not re.search(r"ff|latch|mem|\$sr", kind):
            continue
        if kind not in ("$dff", "$adff", "$dlatch"):
            raise Blocked(f"unsupported RTL state cell {kind}")
        c, p = cell["connections"], cell["parameters"]
        bit = lambda v: int(str(v), 2)  # noqa: E731
        if "CLK_POLARITY" in p and bit(p["CLK_POLARITY"]) != 1:
            raise Blocked("falling-edge RTL flip-flop")
        if kind == "$dlatch" and bit(p["EN_POLARITY"]) != 1:
            raise Blocked("active-low RTL latch")
        for i, q in enumerate(c["Q"]):
            found = sorted(f"{n}[{j}]" for n, j in names.get(q, ())
                           if n in registers)
            if len(found) != 1:
                raise Blocked(f"RTL state bit of {key} is not one register "
                              f"bit: {found}")
            el = {"id": found[0], "cell": key, "q": q, "d": c["D"][i],
                  "kind": "latch" if kind == "$dlatch" else "ff"}
            if kind == "$dlatch":
                el["en"] = c["EN"][0]
            else:
                el["clk"] = c["CLK"][0]
            if kind == "$adff":
                value = p["ARST_VALUE"][::-1][i]
                el["arst"] = (c["ARST"][0], bit(p["ARST_POLARITY"]),
                              int(value))
            out.append(el)
    return out


def cut(module: dict, elements: list) -> dict:
    """The combinational module: see the module docstring."""
    mod = {"attributes": {}, "ports": dict(module["ports"]),
           "cells": dict(module["cells"]),
           "netnames": dict(module["netnames"])}
    ids = [b for net in module["netnames"].values() for b in net["bits"]]
    ids += [b for cell in module["cells"].values()
            for v in cell["connections"].values() for b in v]
    top = max(b for b in ids if isinstance(b, int))

    def fresh():
        nonlocal top
        top += 1
        return top

    def add(name, kind, conns, params):
        dirs = {p: "output" if p == "Y" else "input" for p in conns}
        mod["cells"][name] = {"hide_name": 1, "type": kind, "attributes": {},
                              "parameters": params, "connections": conns,
                              "port_directions": dirs}

    def mux(name, a, b, s):
        y = fresh()
        add(name, "$mux", {"A": [a], "B": [b], "S": [s], "Y": [y]},
            {"WIDTH": 1})
        return y

    for el in elements:
        mod["cells"].pop(el["cell"], None)
    stored, eff, nxt, clk, act, en = [], [], [], [], [], []
    for n, el in enumerate(elements):
        q = el["q"]
        if el["kind"] == "latch":
            s = fresh()
            add(f"$eq_latch{n}", "$mux",
                {"A": [s], "B": [el["d"]], "S": [el["en"]], "Y": [q]},
                {"WIDTH": 1})
            active = "0"
        elif "arst" in el:
            net, polarity, value = el["arst"]
            s = fresh()
            if polarity:
                active = net
            else:
                active = fresh()
                add(f"$eq_not{n}", "$not", {"A": [net], "Y": [active]},
                    {"A_SIGNED": 0, "A_WIDTH": 1, "Y_WIDTH": 1})
            add(f"$eq_arst{n}", "$mux",
                {"A": [s], "B": [str(value)], "S": [active], "Y": [q]},
                {"WIDTH": 1})
        else:
            s, active = q, "0"
        stored.append(s)
        eff.append(q)
        nxt.append(el["d"])
        clk.append(el.get("clk", "0"))
        act.append(active)
        en.append(el.get("en", "0"))

    # An `x` in the RTL (a don't-care) becomes a free input: a proof then
    # holds for either value rather than for the one a solver assumes.
    free = []
    for name, cell in list(mod["cells"].items()):
        conns = {}
        for port, bits in cell["connections"].items():
            out = []
            for b in bits:
                if b in ("x", "z"):
                    b = fresh()
                    free.append(b)
                out.append(b)
            conns[port] = out
        mod["cells"][name] = dict(cell, connections=conns)
    for i, b in enumerate(nxt):
        if b in ("x", "z"):
            nxt[i] = fresh()
            free.append(nxt[i])

    def port(name, direction, bits):
        if bits:
            mod["ports"][name] = {"direction": direction, "bits": bits}
            mod["netnames"][name] = {"hide_name": 0, "bits": bits,
                                     "attributes": {}}

    port("st_in", "input", stored)
    port("x_free", "input", free)
    for name, bits in (("st_eff", eff), ("st_d", nxt), ("st_clk", clk),
                       ("st_act", act), ("st_en", en)):
        port(name, "output", bits)
    return mod


# ------------------------------------------------------------- state map
def relation_labels(smap: dict, netlist_module: dict) -> dict:
    """Sequential instance of the synthesized netlist -> what it holds:
    ("reg", "name[i]"), ("onehot", state number) or ("bin", state bit).

    Architectural registers and the one-hot state come from the flow's
    state map (flow_cpu.state_map).  The rest is named from the nets of
    the netlist as synthesized: port_oh, select_keep and select_latched
    on Q, and the binary copy of `state` Yosys keeps beside the one-hot
    register on D (`state_d[i]`).  A wrong label cannot pass: every label
    is what the obligations then prove."""
    labels = {}

    def put(inst, label):
        if inst in labels:
            raise Blocked(f"{inst} is mapped twice")
        labels[inst] = label

    flops = smap["flops"]
    for name, bits in smap["registers"].items():
        for i, f in enumerate(bits):
            put(flops[f]["inst"], ("reg", f"{name}[{i}]"))
    for j, bits in enumerate(smap["stack"]):
        for i, f in enumerate(bits):
            put(flops[f]["inst"], ("reg", f"stack[{j}][{i}]"))
    if not smap["state"]["one_hot"]:
        raise Blocked("state register is not one-hot")
    for value, f in smap["state"]["bits"].items():
        put(flops[int(f)]["inst"], ("onehot", int(value)))
    names = public_names(netlist_module)
    for el in gate_elements(netlist_module):
        if el["id"] in labels:
            continue
        q = [(n, i) for n, i in names.get(el["q"], ())
             if n in ("port_oh", "select_keep", "select_latched")]
        d = [i for n, i in names.get(el["d"], ()) if n == "state_d"]
        if len(q) == 1:
            put(el["id"], ("reg", "%s[%d]" % q[0]))
        elif len(d) == 1:
            put(el["id"], ("bin", d[0]))
        else:
            raise Blocked(f"missing mapping for sequential cell {el['id']}")
    return labels


def relate(gate: list, rtl: list, labels: dict) -> list:
    """Order `labels` like `gate` and require a complete, two-way map."""
    index = {el["id"]: i for i, el in enumerate(rtl)}
    if sorted(el["id"] for el in gate) != sorted(labels):
        missing = sorted({el["id"] for el in gate} ^ set(labels))
        raise Blocked(f"missing mapping: sequential cells differ from the "
                      f"state map: {missing[:8]}")
    out, used, onehot = [], [], []
    for el in gate:
        kind, value = labels[el["id"]]
        if kind == "reg":
            if value not in index:
                raise Blocked(f"missing mapping: no RTL bit {value}")
            if el["kind"] != rtl[index[value]]["kind"]:
                raise Blocked(f"{value}: flip-flop mapped to a latch")
            used.append(value)
        elif kind == "onehot":
            onehot.append(value)
        out.append((kind, value))
    if sorted(onehot) != list(range(STATE_COUNT)):
        raise Blocked("missing mapping: one-hot state is not complete")
    wanted = [i for i in index if not i.startswith("state[")]
    if sorted(used) != sorted(wanted):
        missing = sorted(set(wanted) ^ set(used))
        raise Blocked(f"missing mapping for RTL bits: {missing[:8]}")
    if sorted(i for i in index if i.startswith("state[")) != [
            f"state[{i}]" for i in range(4)]:
        raise Blocked("RTL state register is not four bits")
    return out


# ----------------------------------------------------------------- miter
def miter(gate: dict, rtl: dict, gels: list, rels: list, rel: list) -> tuple:
    """-> (Verilog of module `miter`, obligations)."""
    index = {el["id"]: i for i, el in enumerate(rels)}
    ng, nr = len(gels), len(rels)
    sb = [index[f"state[{i}]"] for i in range(4)]

    def state(vec):
        return "{%s}" % ", ".join(f"{vec}[{i}]" for i in reversed(sb))

    def image(vec, k):
        kind, value = rel[k]
        if kind == "reg":
            return f"{vec}[{index[value]}]"
        if kind == "bin":
            return f"{vec}[{sb[value]}]"
        return f"({state(vec)} == 4'd{value})"

    ports = gate["ports"]
    outputs = [(n, len(p["bits"])) for n, p in rtl["ports"].items()
               if p["direction"] == "output" and not n.startswith("st_")]
    if sorted(outputs) != sorted(
            (n, len(p["bits"])) for n, p in ports.items()
            if p["direction"] == "output" and not n.startswith("st_")):
        raise Blocked("the two sides have different outputs")
    inputs = {n: len(p["bits"]) for n, p in rtl["ports"].items()
              if p["direction"] == "input" and n in SHARED}
    if sorted(inputs) != sorted(SHARED):
        raise Blocked("RTL inputs differ from the shared inputs")

    head = [f"input [{w - 1}:0] {n}" if w > 1 else f"input {n}"
            for n, w in inputs.items()]
    head += [f"input [{nr - 1}:0] r_st", f"input [{nr - 1}:0] rr_st",
             f"input [{ng - 1}:0] g_free", "output inv"]
    v, obs = [], []

    def width(mod, name):
        return len(mod["ports"].get(name, {}).get("bits", ()))

    def instance(mod, name, inst, st, reset):
        conns = [f".{p}({'1' + chr(39) + 'b0' if reset and p == 'rst_n' else p})"
                 for p in inputs]
        conns.append(f".st_in({st})")
        if width(mod, "x_free"):
            head.append(f"input [{width(mod, 'x_free') - 1}:0] {inst}_x")
            conns.append(f".x_free({inst}_x)")
        for p, port in mod["ports"].items():
            if port["direction"] == "output":
                v.append(f"wire [{len(port['bits']) - 1}:0] {inst}_{p};")
                conns.append(f".{p}({inst}_{p})")
        v.append(f"{name} {inst} ({', '.join(conns)});")

    v.append(f"wire [{ng - 1}:0] gs_in, gr_in;")
    for k in range(ng):
        v.append(f"assign gs_in[{k}] = {image('r_st', k)};")
        kind, value = rel[k]
        free = f"g_free[{k}]"
        # unreset storage starts with arbitrary but equal contents
        if kind == "reg" and "arst" not in rels[index[value]] \
                and gels[k]["kind"] == "ff":
            free = f"rr_st[{index[value]}]"
        v.append(f"assign gr_in[{k}] = {free};")
    instance(gate, "gate", "gs", "gs_in", False)
    instance(rtl, "rtl", "rs", "r_st", False)
    instance(gate, "gate", "gr", "gr_in", True)
    instance(rtl, "rtl", "rr", "rr_st", True)
    v.append(f"assign inv = {state('r_st')} < 4'd{STATE_COUNT};")

    def ob(category, point, bad, assume=("inv",)):
        name = f"ob_{len(obs)}"
        head.append(f"output {name}")
        v.append(f"assign {name} = {bad};")
        obs.append({"name": name, "category": category, "point": point,
                    "assume": list(assume)})

    for name, w in outputs:
        for i in range(w):
            ob("output", f"{name}[{i}]" if w > 1 else name,
               f"gs_{name}[{i}] ^ rs_{name}[{i}]")
    for k, el in enumerate(gels):
        kind, value = rel[k]
        point = value if kind == "reg" else \
            f"state.{'onehot' if kind == 'onehot' else 'binary'}[{value}]"
        point = f"{point} ({el['id']})"
        j = index.get(value) if kind == "reg" else sb[0]
        resettable = "arst" in rels[j]
        assume = ("inv", "rst_n") if resettable else ("inv",)
        ob("reset", point, f"gr_st_eff[{k}] ^ {image('rr_st_eff', k)}", ())
        if el["kind"] == "latch":
            ob("latch_next", point,
               f"gs_st_eff[{k}] ^ {image('rs_st_eff', k)}")
            ob("latch_enable", point, f"gs_st_en[{k}] ^ rs_st_en[{j}]")
            continue
        ob("next_state" if kind == "reg" else "fsm_next", point,
           f"gs_st_d[{k}] ^ {image('rs_st_d', k)}", assume)
        ob("clock", point, f"gs_st_clk[{k}] ^ clk", ())
        want = "~rst_n" if resettable else "1'b0"
        ob("async_control", point, f"gs_st_act[{k}] ^ {want}", ())
    for j, el in enumerate(rels):
        if el["kind"] != "ff":
            continue
        ob("clock", f"RTL {el['id']}", f"rs_st_clk[{j}] ^ clk", ())
        want = "~rst_n" if "arst" in el else "1'b0"
        ob("async_control", f"RTL {el['id']}", f"rs_st_act[{j}] ^ {want}", ())

    hot = [k for v_ in range(STATE_COUNT) for k in range(ng)
           if rel[k] == ("onehot", v_)]

    def vector(vec):
        return "{%s}" % ", ".join(f"{vec}[{k}]" for k in reversed(hot))

    d = vector("gs_st_d")
    ob("fsm_valid", "next one-hot state has exactly one bit",
       f"({d} == 12'd0) || (({d} & ({d} - 12'd1)) != 12'd0)",
       ("inv", "rst_n"))
    ob("fsm_valid", "next RTL state is a legal state",
       f"{state('rs_st_d')} >= 4'd{STATE_COUNT}", ("inv", "rst_n"))
    ob("fsm_valid", "reset decodes as S_FETCH and nothing else",
       f"({vector('gr_st_eff')} != 12'd1) || ({state('rr_st_eff')} != 4'd0)",
       ())
    groups = group(obs)
    for g in groups:
        head.append(f"output {g['name']}")
        v.append(f"assign {g['name']} = |{{{', '.join(g['members'])}}};")
    text = "module miter(%s);\n%s\nendmodule\n" % (
        ",\n  ".join(head), "\n".join(v))
    return text, obs, groups


def group(obs: list) -> list:
    """Obligations with the same assumptions, GROUP at a time.  Proving
    that a group's OR is 0 proves every member; a group that is not
    proved is split and each member stated on its own."""
    same = {}
    for o in obs:
        same.setdefault(tuple(o["assume"]), []).append(o["name"])
    out = []
    for assume, names in same.items():
        for i in range(0, len(names), GROUP):
            out.append({"name": f"grp_{len(out)}", "assume": list(assume),
                        "members": names[i:i + GROUP]})
    return out


def sat_script(targets: list) -> list:
    out = []
    for o in targets:
        sets = "".join(f" -set {a} 1" for a in o["assume"])
        out += [f"log @@{o['name']}@@",
                f"sat -timeout {SAT_TIMEOUT_S} -prove {o['name']} 0{sets}"
                " -show clk,rst_n,prog_data,data_i,irq,r_st miter"]
    return out


def expected_counts(rtl_module: dict, rels: list, gels: list) -> dict:
    """Point counts from the RTL and the netlist's sequential instances,
    independent of which obligations the miter happened to emit."""
    outputs = sum(len(p["bits"]) for p in rtl_module["ports"].values()
                  if p["direction"] == "output")
    latches = sum(e["kind"] == "latch" for e in rels)
    storage = sum(e["kind"] == "ff" and not e["id"].startswith("state[")
                  for e in rels)
    gff = sum(e["kind"] == "ff" for e in gels)
    rff = sum(e["kind"] == "ff" for e in rels)
    return {"output": outputs, "next_state": storage,
            "fsm_next": gff - storage, "latch_next": latches,
            "latch_enable": latches, "reset": len(gels),
            "clock": gff + rff, "async_control": gff + rff, "fsm_valid": 3}


def parse_results(log: str, obs: list) -> tuple:
    """-> ({name: "proved" | "mismatch" | "unresolved"}, vacuity ok,
    {name: counterexample lines})."""
    parts = re.split(r"^@@(\S+)@@$", log, flags=re.M)
    blocks = dict(zip(parts[1::2], parts[2::2]))
    results, examples = {}, {}
    for o in obs:
        text = blocks.get(o["name"], "")
        ok = text.count("SAT proof finished - no model found: SUCCESS!")
        bad = text.count("SAT proof finished - model found: FAIL!")
        if (ok, bad) == (1, 0):
            results[o["name"]] = "proved"
        elif (ok, bad) == (0, 1):
            results[o["name"]] = "mismatch"
            rows = re.findall(r"^\s*\\(\S+)\s+\S+\s+\S+\s+([01]+)\s*$",
                              text, re.M)
            examples[o["name"]] = dict(rows)
        else:
            results[o["name"]] = "unresolved"
    vacuity = "SAT solving finished - model found:" in blocks.get(
        "vacuity", "")
    return results, vacuity, examples


def verdict(expected: dict, obs: list, results: dict, vacuity: bool) -> tuple:
    """-> (status, reasons, per-category counts).  PASS only when every
    expected point of every category was proved."""
    counts = {c: {"expected": n, "proved": 0, "mismatch": 0, "unresolved": 0,
                  "skipped": 0} for c, n in expected.items()}
    reasons = []
    for o in obs:
        c = counts.get(o["category"])
        if c is None:
            reasons.append(f"unexpected category {o['category']}")
            continue
        c[results.get(o["name"], "unresolved")] += 1
    for name, c in counts.items():
        ran = c["proved"] + c["mismatch"] + c["unresolved"]
        c["skipped"] = max(c["expected"] - ran, 0)
        if ran != c["expected"]:
            reasons.append(f"{name}: {ran} points, expected {c['expected']}")
    unresolved = sum(c["unresolved"] for c in counts.values())
    mismatch = sum(c["mismatch"] for c in counts.values())
    if unresolved:
        reasons.append(f"{unresolved} unresolved points")
    if not vacuity:
        reasons.append("the proof assumptions were not shown satisfiable")
    status = "BLOCKED" if reasons else "PASS"
    if mismatch:
        status = "FAIL"
        reasons.insert(0, f"{mismatch} mismatching points")
    return status, reasons, counts


def decode(model: dict, order: list) -> dict:
    """A counterexample with the RTL state vector split into registers."""
    out = {k: v for k, v in model.items() if k != "r_st"}
    bits = model.get("r_st", "")[::-1]
    if len(bits) == len(order):
        regs = {}
        for name, value in zip(order, bits):
            reg, i = name.rsplit("[", 1)
            regs.setdefault(reg, {})[int(i[:-1])] = value
        out["registers"] = {
            reg: "".join(v[i] for i in sorted(v, reverse=True))
            for reg, v in sorted(regs.items())}
    return out


def complete(record: dict) -> list:
    """-> reasons a proof record does not prove every expected point."""
    reasons = []
    counts = record.get("counts") or {}
    if record.get("verdict") != "PASS":
        reasons.append(f"proof verdict is {record.get('verdict')!r}")
    if sorted(counts) != sorted(CATEGORIES):
        reasons.append("categories are missing")
    for name, c in sorted(counts.items()):
        if c.get("expected", 0) <= 0 or c.get("proved") != c.get("expected") \
                or any(c.get(k) != 0
                       for k in ("mismatch", "unresolved", "skipped")):
            reasons.append(f"{name}: not every expected point is proved")
    return reasons


def control_verdict(proof: dict) -> tuple:
    """A control is rejected only by a genuine mismatch: a solver model
    for a named point, with every point reached."""
    counts = proof["counts"].values()
    if any(c["unresolved"] or c["skipped"] for c in counts):
        return "BLOCKED", ["control proof is incomplete"]
    if proof["verdict"] == "FAIL" and any(
            f["result"] == "mismatch" and "counterexample" in f
            for f in proof["failing"]):
        return "PASS", []
    if proof["verdict"] == "PASS":
        return "FAIL", ["the control was proved equivalent"]
    return "BLOCKED", ["no mismatch with a counterexample: "
                       + "; ".join(proof["reasons"])]


def control_record(control: dict, expected: dict) -> list:
    """-> reasons a recorded control's counts and named mismatches do not
    support its PASS verdict (`expected`: the product's points)."""
    counts = control.get("counts") or {}
    failing = control.get("failing") or []
    reasons = []
    if control.get("verdict") != "PASS":
        reasons.append("verdict is not PASS")
    if control.get("proof_verdict") != "FAIL":
        reasons.append("its proof did not fail")
    if sorted(counts) != sorted(CATEGORIES):
        reasons.append("categories are missing")
    if any(f.get("category") not in counts or f.get("result") != "mismatch"
           or not f.get("point") for f in failing):
        reasons.append("a failing point is not a named mismatch")
    if len({(f.get("category"), f.get("point")) for f in failing}) \
            != len(failing):
        reasons.append("a failing point is listed twice")
    for name, c in sorted(counts.items()):
        named = [f for f in failing if f.get("category") == name]
        if c.get("expected") != expected.get(name) \
                or any(c.get(k) != 0 for k in ("unresolved", "skipped")) \
                or c.get("proved", -1) < 0 \
                or c.get("proved", 0) + c.get("mismatch", 0) \
                != c.get("expected") \
                or c.get("mismatch") != len(named):
            reasons.append(f"{name}: counts and failing points disagree")
        elif named and not any(f.get("counterexample") for f in named):
            reasons.append(f"{name}: no counterexample")
    if not failing:
        reasons.append("no mismatching point is named")
    return reasons


def stale(record: dict, current: dict) -> list:
    """-> reasons committed evidence does not cover the current inputs."""
    recorded = record.get("digests") or {}
    reasons = [f"stale evidence: {key} differs" for key in sorted(current)
               if recorded.get(key) != current[key]]
    product = record.get("product") or {}
    reasons += complete(product)
    if product.get("failing") != [] or product.get("reasons") != [] \
            or record.get("reasons") != []:
        reasons.append("a passing record lists failing points or reasons")
    expected = {n: c.get("expected")
                for n, c in (product.get("counts") or {}).items()}
    controls = record.get("controls") or {}
    for name in CONTROLS:
        why = control_record(controls.get(name) or {}, expected)
        if why:
            reasons.append(f"control {name} is not shown to fail: "
                           + "; ".join(why))
    if record.get("verdict") != "PASS":
        reasons.append(f"evidence verdict is {record.get('verdict')!r}")
    return reasons


def prove(rtl: Path, netlist: Path, models: Path, smap: dict,
          synth_netlist: Path, work: Path) -> dict:
    """The whole proof of `netlist` against `rtl`.  `smap` and
    `synth_netlist` are the state map and the netlist it was derived from
    (before hold repair)."""
    work.mkdir(parents=True, exist_ok=True)
    primitives = models.parent / "primitives.v"
    if not primitives.is_file() or hashlib.sha256(
            primitives.read_bytes()).hexdigest() != PRIMITIVES_SHA256:
        raise Blocked("unsupported cell model: primitives.v is not the "
                      "reviewed one")
    rtl_mod = elaborate_rtl(rtl, work / "rtl")
    gate_mod = elaborate_gate(netlist, models, work / "gate")
    base_mod = elaborate_gate(synth_netlist, models, work / "synth")
    check_interfaces(rtl_mod, gate_mod, "proved")
    check_interfaces(rtl_mod, base_mod, "synthesized")
    gels = gate_elements(gate_mod)
    registers = {n for n in rtl_mod["netnames"]
                 if n in smap["registers"] or n.startswith("stack[")}
    registers |= {"state", "port_oh", "select_keep", "select_latched"}
    rels = rtl_elements(rtl_mod, registers)
    labels = relation_labels(smap, base_mod)
    before = {e["id"]: e["kind"] for e in gate_elements(base_mod)}
    after = {e["id"]: (gate_mod["cells"][e["cell"]]["type"]) for e in gels}
    if after != {i: base_mod["cells"][i]["type"] for i in before}:
        raise Blocked("missing mapping: the repaired netlist's sequential "
                      "cells are not the synthesized ones")
    rel = relate(gels, rels, labels)
    gcut, rcut = cut(gate_mod, gels), cut(rtl_mod, rels)
    text, obs, groups = miter(gcut, rcut, gels, rels, rel)
    (work / "pair.json").write_text(
        json.dumps({"modules": {"gate": gcut, "rtl": rcut}}),
        encoding="utf-8")
    (work / "miter.v").write_text(text, encoding="utf-8")
    load = ["read_json pair.json", "read_verilog miter.v",
            "hierarchy -check -top miter", "flatten", "opt_clean",
            "check -assert"]

    def solve(script, name):
        return yosys("\n".join(load + script) + "\n", work, work / name)

    log = solve(["log @@vacuity@@", "sat -set inv 1 -set rst_n 1 miter"]
                + sat_script(groups), "groups.log")
    proved, vacuity, _ = parse_results(log, groups)
    results = {m: "proved" for g in groups
               if proved[g["name"]] == "proved" for m in g["members"]}
    split = [o for o in obs if o["name"] not in results]
    examples = {}
    if split:
        more, _, examples = parse_results(
            solve(sat_script(split), "points.log"), split)
        results.update(more)
    status, reasons, counts = verdict(
        expected_counts(rtl_mod, rels, gels), obs, results, vacuity)
    order = [e["id"] for e in rels]
    failing, shown = [], set()
    for o in obs:
        if results[o["name"]] == "proved":
            continue
        entry = {"category": o["category"], "point": o["point"],
                 "result": results[o["name"]]}
        # one counterexample per category
        if o["name"] in examples and o["category"] not in shown:
            shown.add(o["category"])
            entry["counterexample"] = decode(examples[o["name"]], order)
        failing.append(entry)
    mapping = {el["id"]: list(r) for el, r in zip(gels, rel)}
    return {"verdict": status, "reasons": reasons, "counts": counts,
            "failing": failing, "mapping": mapping,
            "rtl_dont_care_bits": len(rcut["ports"].get(
                "x_free", {}).get("bits", ()))}

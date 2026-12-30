"""Equivalence of the mapped CPU core with its RTL (issue #109).

Default (check) mode rebuilds the netlist the CPU flow uses for layout --
`klt synthesize` of the committed request, then flow_cpu's hold repair --
requires it to be the one flow/evidence/cpu-hold.json names, proves it
equivalent to the unmutated rtl/adderless_core.v (tools/equiv.py), runs
both controls and requires flow/evidence/cpu-equiv.json to reproduce.
`--write` records that file.  `--current` needs no tool or PDK: it only
checks that the committed evidence is complete and covers the artifacts in
the checkout.

PASS 0, FAIL 1 (a mismatch, a control not rejected, stale or unreproduced
evidence), BLOCKED 2 (a proof could not be set up, run or completed).
"""

from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(REPO / "tools"))
sys.path.insert(0, str(REPO / "flow"))
import equiv  # noqa: E402
import flow_cpu as cpu  # noqa: E402

EVIDENCE = Path("flow/evidence/cpu-equiv.json")
HOLD = Path("flow/evidence/cpu-hold.json")
MAPPED = Path("verification/evidence/cpu-mapped.json")
RTL_CORE = "rtl/adderless_core.v"
PROVER = ("tools/equiv.py", "flow/flow_equiv.py")
# digest key -> the shipped netlist whose bytes have to have it
NETLISTS = {
    "netlist_sha256": "flow/netlists/adderless_core_hold.v",
    "synth_netlist_sha256": "flow/netlists/adderless_core_synth.v",
}
SUBSTITUTE = ("nand2_1", "nor2_1")  # same pins, different function
ASSUMPTIONS = [
    "Zero-delay, two-valued logic. Timing, setup/hold, recovery/removal and "
    "metastability are not proved here (STA covers timing).",
    "One clock, clk. Flip-flops capture on its rising edge. The select "
    "latch is transparent while clk is low or rst_n is low and holds "
    "otherwise; at a rising edge it keeps the value it had before the edge.",
    "Inputs (prog_data, data_i, irq) do not change at a clock edge; apart "
    "from that they are arbitrary in every step, with no program or "
    "protocol constraint. Both sides receive the same values.",
    "rst_n is asynchronous and active low; it is arbitrary in the output, "
    "latch and unreset-storage obligations, and held high for the captured "
    "value of a flip-flop that has a reset. Its release does not coincide "
    "with a clock edge.",
    "Storage without a reset (r0-r6, stack) starts with arbitrary but equal "
    "binary contents on the two sides. X is not modelled. Every don't-care "
    "(x) in the elaborated RTL is a free input of the proof.",
    "State relation: the flow's state map; port_oh, select_keep and "
    "select_latched by net name; state is one-hot in the netlist, with a "
    "binary copy, and both are functions of the RTL state (0 to 11).",
]


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def netlist_reasons(root: Path, netlist: Path | None) -> list:
    """-> reasons the netlist files are not the ones the flow recorded."""
    hold = json.loads((root / HOLD).read_text())
    mapped = json.loads((root / MAPPED).read_text())["provenance"]
    reasons = []
    for key, name in NETLISTS.items():
        path = netlist if netlist and key == "netlist_sha256" else root / name
        if sha256(path) != hold[key]:
            reasons.append(f"stale evidence: {path.name} is not the netlist "
                           f"{HOLD} names")
    if mapped["state_map_derived_from_netlist_sha256"] \
            != hold["synth_netlist_sha256"]:
        reasons.append("stale evidence: the state map is not of the "
                       "synthesized netlist")
    return reasons


def current_digests(root: Path, netlist: Path | None = None) -> dict:
    """The inputs in the checkout that committed evidence has to name."""
    hold = json.loads((root / HOLD).read_text())
    mapped = json.loads((root / MAPPED).read_text())
    return {
        "rtl_sha256": sha256(root / RTL_CORE),
        "netlist_sha256": sha256(netlist) if netlist
        else hold["netlist_sha256"],
        "synth_netlist_sha256": hold["synth_netlist_sha256"],
        "cell_models_sha256": mapped["provenance"]["cell_models_sha256"],
        "state_map_sha256": mapped["provenance"]["state_map_sha256"],
        "prover_sha256": {p: sha256(root / p) for p in PROVER},
    }


def current(root: Path, netlist: Path | None) -> int:
    try:
        record = json.loads((root / EVIDENCE).read_text())
        reasons = equiv.stale(record, current_digests(root, netlist))
        reasons += netlist_reasons(root, netlist)
    except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
        print(f"BLOCKED: cannot read the evidence or its inputs: {exc!r}")
        return equiv.EXIT["BLOCKED"]
    for reason in reasons:
        print(f"FAIL: {reason}")
    if not reasons:
        print("PASS: the equivalence evidence covers the current artifacts")
    return equiv.EXIT["FAIL" if reasons else "PASS"]


def state_map_sha256(smap: dict, work: Path) -> str:
    """The digest of the state map as flow_cpu writes it, which is the one
    verification/evidence/cpu-mapped.json names."""
    cpu.dump(work / "state-map.json", smap)
    return sha256(work / "state-map.json")


def build(klt: Path, env: dict, na, libs: Path, work: Path,
          defines=None) -> dict:
    """Synthesize and hold-repair one core, as the CPU flow does."""
    work.mkdir(parents=True)
    s = cpu.synth(klt, env, [REPO / r for r in cpu.RTL], equiv.TOP,
                  work / "synth", defines)
    if s["report"] is None:
        raise equiv.Blocked(f"synthesis: {s['why']}")
    reasons = cpu.synth_gate(s["report"], s["sha"])
    if reasons:
        raise equiv.Blocked("synthesis: " + "; ".join(reasons))
    repaired = cpu.hold_repair(na, s["netlist"], libs, work / "hold")
    if repaired["netlist"] is None or repaired["status"] != "PASS":
        raise equiv.Blocked("hold repair: " + "; ".join(repaired["reasons"]))
    try:
        smap = cpu.state_map(na, s["text"], s["log"].read_text())
    except (ValueError, KeyError) as exc:
        raise equiv.Blocked(f"missing mapping: {exc}") from exc
    return {"netlist": repaired["netlist"], "synth": s["netlist"],
            "sha": repaired["sha"], "synth_sha": s["sha"], "smap": smap,
            "smap_sha": state_map_sha256(smap, work)}


def substitute(netlist: Path, out: Path) -> dict:
    """The product netlist with its first NAND2 turned into a NOR2."""
    text = netlist.read_text()
    old, new = (f"{equiv.LIB}__{c}" for c in SUBSTITUTE)
    found = re.search(rf"^\s*{old} (\S+) \(", text, re.M)
    if not found:
        raise equiv.Blocked(f"no {old} instance to substitute")
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(text[:found.start()]
                   + found.group(0).replace(old, new)
                   + text[found.end():], encoding="utf-8")
    return {"instance": found.group(1), "from": old, "to": new,
            "netlist_sha256": sha256(out)}


def tool_versions(klt: Path) -> dict:
    """The tools the proof runs; unlike flow_cpu.versions, not iverilog."""
    out = {}
    for name, argv in (("klt", [str(klt), "--version"]),
                       ("yosys", ["yosys", "-V"]),
                       ("openroad", ["openroad", "-version"])):
        proc = subprocess.run(argv, capture_output=True, text=True)
        out[name] = (proc.stdout + proc.stderr).strip().splitlines()[0][:160]
    return out


def run_proofs(klt: Path, env: dict, pdk: Path, work: Path) -> dict:
    na = cpu.load_module("check_no_adder", REPO / "tools/check_no_adder.py")
    models = pdk / f"{equiv.LIB}.v"
    hold = json.loads((REPO / HOLD).read_text())
    rtl = REPO / RTL_CORE

    def proof(netlist, built, name):
        return equiv.prove(rtl, netlist, models, built["smap"],
                           built["synth"], work / name / "proof")

    golden = build(klt, env, na, pdk.parent, work / "product")
    reasons = [f"rebuilt {key} netlist is not the one {HOLD} names"
               for key, got, want in (
                   ("repaired", golden["sha"], hold["netlist_sha256"]),
                   ("synthesized", golden["synth_sha"],
                    hold["synth_netlist_sha256"]))
               if got != want]
    product = proof(golden["netlist"], golden, "product")
    print(f"product: {product['verdict']} " + "; ".join(product["reasons"]))

    controls = {}
    mutant = build(klt, env, na, pdk.parent, work / "mutant",
                   {"ADDERLESS_MUTATE": None})
    subst = substitute(golden["netlist"], work / "substitution" / "sub.v")
    for name, netlist, built, what in (
            ("mutant", mutant["netlist"], mutant,
             {"defines": ["ADDERLESS_MUTATE"],
              "netlist_sha256": mutant["sha"]}),
            ("substitution", work / "substitution" / "sub.v", golden, subst)):
        got = proof(netlist, built, name)
        status, why = equiv.control_verdict(got)
        controls[name] = {**what, "verdict": status, "reasons": why,
                          "proof_verdict": got["verdict"],
                          "counts": got["counts"],
                          "failing": got["failing"]}
        print(f"control {name}: {status} "
              f"({len(got['failing'])} failing points)")

    digests = current_digests(REPO)
    if golden["smap_sha"] != digests["state_map_sha256"]:
        reasons.append(f"rebuilt state map is not the one {MAPPED} names")
    digests.update(state_map_sha256=golden["smap_sha"])
    digests.update(netlist_sha256=golden["sha"],
                   synth_netlist_sha256=golden["synth_sha"],
                   cell_models_sha256={
                       n: sha256(pdk / n)
                       for n in ("primitives.v", f"{equiv.LIB}.v")})
    statuses = [product["verdict"]] + [c["verdict"] for c in controls.values()]
    if reasons:
        statuses.append("FAIL")
    for name, control in controls.items():
        if control["verdict"] != "PASS":
            reasons.append(f"control {name}: " + "; ".join(control["reasons"]))
    status = "BLOCKED" if "BLOCKED" in statuses else \
        "FAIL" if "FAIL" in statuses else "PASS"
    return {"verdict": status, "reasons": product["reasons"] + reasons,
            "digests": digests,
            "assumptions": ASSUMPTIONS, "product": product,
            "controls": controls}


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    mode = ap.add_mutually_exclusive_group()
    mode.add_argument("--write", action="store_true")
    mode.add_argument("--current", action="store_true")
    ap.add_argument("--netlist", type=Path,
                    help="with --current: hash this netlist in place of the "
                    "one cpu-hold.json names")
    ap.add_argument("--root", type=Path, default=REPO, help=argparse.SUPPRESS)
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    args = ap.parse_args(argv)
    if args.current:
        return current(args.root, args.netlist)

    klt = Path(args.venv).resolve() / "bin" / "klt"
    env = dict(os.environ, PDK=cpu.PDK_VARIANT)
    try:
        pin = cpu.load_module("toolchain_pin", REPO / "layout/toolchain_pin.py")
        try:
            problems = pin.check_pin(klt, pin.load_pin(str(REPO)),
                                     needed=["synthesize"])
        except pin.PinError as exc:
            problems = [str(exc)]
        if problems:
            raise equiv.Blocked("toolchain pin: " + "; ".join(problems))
        missing = [b for b in ("yosys", "openroad") if not shutil.which(b)]
        if missing:
            raise equiv.Blocked("not on PATH: " + ", ".join(missing))
        found = subprocess.run(
            [str(klt), "pdk", "find", "--format", "json", "--pdk",
             cpu.PDK_VARIANT], capture_output=True, text=True, env=env,
            check=True).stdout
        pdk = Path(json.loads(found)["root"]) / cpu.PDK_VARIANT / \
            "libs.ref" / equiv.LIB / "verilog"
        lock = cpu.build_lock()  # noqa: F841 -- held until main returns
        work = REPO / cpu.BUILD_REL / "equiv"
        shutil.rmtree(work, ignore_errors=True)
        versions = tool_versions(klt)
        record = run_proofs(klt, env, pdk, work)
    except (equiv.Blocked, OSError, subprocess.SubprocessError,
            ValueError, KeyError) as exc:
        print(f"BLOCKED: {exc}")
        return equiv.EXIT["BLOCKED"]
    record.update(
        schema="adderless.equivalence/1", tool_versions=versions,
        command="make flow-equiv-write",
        generated_at=datetime.datetime.now(
            datetime.UTC).isoformat(timespec="seconds"))
    cpu.dump(work / "cpu-equiv.json", record)
    status = record["verdict"]
    for reason in record["reasons"]:
        print(f"{status}: {reason}")
    if status != "BLOCKED" and args.write:
        cpu.dump(REPO / EVIDENCE, record)
    elif status != "BLOCKED":
        try:
            committed = json.loads((REPO / EVIDENCE).read_text())
        except (OSError, ValueError) as exc:
            print(f"BLOCKED: no committed evidence: {exc}")
            return equiv.EXIT["BLOCKED"]
        # `command` and the time stamp say how a record was made
        differs = [k for k in sorted(set(record) | set(committed))
                   if k not in ("generated_at", "command")
                   and record.get(k) != committed.get(k)]
        if differs:
            print("FAIL: committed evidence does not reproduce: "
                  + ", ".join(differs))
            return equiv.EXIT["FAIL"]
    print(f"equivalence: {status}")
    return equiv.EXIT[status]


if __name__ == "__main__":
    sys.exit(main())

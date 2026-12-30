"""No-adder, directed and agreement checks on the routed CPU netlist (issue #107).

Place-and-route adds cells after flow_cpu.py's checks ran: the clock tree
and its own repair buffers.  This runner repeats the DR-0001 structural
no-adder check, the directed CPU suite and the DR-0005 agreement suite on
the as-built netlist flow_physical.py signs off
(flow/build/par-cpu/adderless_core.v), through flow_cpu.py's own request
writer, judges and checker.  Zero delay, PDK functional cell models.

The netlist must be the one flow/evidence/cpu-par.json names
(route_artifacts), and the synthesized netlist the state map comes from
must be the one it names too (place-and-route keeps flip-flop instance
names).  Run after `make flow-cpu-par`.  Writes (--write) or checks
flow/evidence/cpu-routed.json; exit 0 PASS, 1 FAIL or drift, 2 BLOCKED.
"""

from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import flow_cpu as cpu  # noqa: E402

REPO = cpu.REPO
WORK = REPO / cpu.BUILD_REL / "routed"
NETLIST = REPO / cpu.BUILD_REL / "par-cpu" / "adderless_core.v"
SYNTH = REPO / cpu.BUILD_REL / "synth-cpu"
EVIDENCE = cpu.EVID / "cpu-routed.json"


class Blocked(Exception):
    pass


def suite(klt: Path, env: dict, name: str, smap: Path, models: Path,
          **kwargs) -> dict:
    req = cpu.fv_request(WORK / f"request-{name}.json", NETLIST, smap,
                         models, **kwargs)
    report, _, why = cpu.run(
        [str(klt), "functional-verification", str(req), "--outdir",
         str(WORK / f"run-{name}"), "--format", "json"], env)
    if report is None:
        raise Blocked(f"{name} suite: {why}")
    return report


def observe(klt: Path, env: dict) -> dict:
    na = cpu.load_module("check_no_adder", REPO / "tools/check_no_adder.py")
    agr = cpu.load_module("agreement_runner", REPO / "tools/agreement.py")
    from agreement import traces

    par = json.loads((cpu.EVID / "cpu-par.json").read_text())["flow"]
    synth, log = SYNTH / "adderless_core_synth.v", SYNTH / "synth_adderless_core.run.log"
    for path in (NETLIST, synth, log):
        if not path.is_file():
            raise Blocked(f"missing {path.relative_to(REPO)}: run flow-cpu-par first")
    sha, synth_sha = cpu.sha256(NETLIST), cpu.sha256(synth)
    if sha != par["route_artifacts"][NETLIST.name] or \
            synth_sha != par["synth_netlist_sha256"]:
        raise Blocked("netlists in flow/build/ are not the ones cpu-par.json names")

    found, _, why = cpu.run([str(klt), "pdk", "find", "--format", "json",
                             "--pdk", cpu.PDK_VARIANT], env)
    if found is None:
        raise Blocked(f"PDK discovery: {why}")
    models = Path(found["root"]) / cpu.PDK_VARIANT / "libs.ref" / cpu.LIB / "verilog"

    shutil.rmtree(WORK, ignore_errors=True)
    WORK.mkdir(parents=True)
    reasons = []

    elab = WORK / "elab.json"
    proc = cpu.run_group(
        ["yosys", "-q", "-p", f"read_verilog {cpu.RTL[0]}; hierarchy -top "
         f"adderless_core; proc; write_json {elab}"], cwd=REPO)
    if proc.returncode or not elab.exists():
        raise Blocked(f"elaboration: {proc.stderr[-300:]}")
    status, why, rep = cpu.noadder_verdict(
        cpu.noadder(na, NETLIST, elab, WORK / "no-adder.json"))
    if status == "BLOCKED":
        raise Blocked("; ".join(why))
    reasons += [f"no-adder: {r}" for r in why]

    smap = WORK / "state-map.json"
    cpu.dump(smap, cpu.state_map(na, synth.read_text(), log.read_text()))

    directed = suite(klt, env, "directed", smap, models)
    dstatus, bad, _ = cpu.sim_verdict(directed, False)
    if dstatus == "BLOCKED":
        raise Blocked("; ".join(bad))
    if dstatus != "PASS":
        reasons.append(f"directed tests failed: {bad}")

    tdir = WORK / "agreement-traces"
    for program in agr.LOADED.programs.values():
        traces.write(tdir, program.name, "sim", traces.sim_records(program))
    agreement = suite(klt, env, "agreement", smap, models,
                      module=cpu.AGREEMENT_MODULE, traces=tdir)
    astatus, areasons, rows = cpu.agreement_verdict(agreement, tdir, False, agr)
    if astatus == "BLOCKED":
        raise Blocked("; ".join(areasons))
    reasons += areasons if astatus != "PASS" else []

    def passed(report):
        return {t["name"]: t["status"] for t in report["tests"]}

    return {
        "claim": "the routed CPU netlist, cells added by place-and-route "
                 "included, has no adder or two-word carry and passes the "
                 "directed and agreement suites at zero delay",
        "netlist_sha256": sha,
        "synth_netlist_sha256": synth_sha,
        "cells": cpu.cell_counts(na, NETLIST.read_text()),
        "noadder": {k: rep[k] for k in ("verdict", "failures", "incomplete",
                                        "two_word_carries",
                                        "excluded_signatures")},
        "directed_tests": passed(directed),
        "agreement_tests": passed(agreement),
        "agreement_rows_compared": rows,
        "verdict": "FAIL" if reasons else "PASS",
        "reasons": reasons,
    }


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawTextHelpFormatter)
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--venv", default=str(REPO / ".venv-fv"))
    args = ap.parse_args()
    env = dict(os.environ, PDK=cpu.PDK_VARIANT)
    try:
        with cpu.build_lock():
            record = observe(Path(args.venv) / "bin" / "klt", env)
    except (Blocked, OSError, ValueError, KeyError) as exc:
        print(f"flow-routed: BLOCKED: {exc}")
        return cpu.EXIT["BLOCKED"]
    print(f"flow-routed: {record['verdict']} " + "; ".join(record["reasons"]))
    if args.write:
        cpu.dump(EVIDENCE, record)
        print(f"WROTE {EVIDENCE.relative_to(REPO)}")
    else:
        if not EVIDENCE.is_file():
            print("flow-routed: BLOCKED: no committed evidence")
            return cpu.EXIT["BLOCKED"]
        diffs = cpu.diff_paths(json.loads(EVIDENCE.read_text()), record)
        if diffs:
            print("evidence drift: " + ", ".join(diffs[:8]))
            return cpu.EXIT["FAIL"]
    return cpu.EXIT[record["verdict"]]


if __name__ == "__main__":
    sys.exit(main())

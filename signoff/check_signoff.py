#!/usr/bin/env python3
"""Check that the committed signoff record still follows from the tree.

The following have to hold:

- each attestation envelope reproduces from its inventory
  (`klt signoff --attest N --check`), which names a changed file;
- the tier report reproduces from the block manifest
  (`klt signoff --manifest ... --check`), which catches a hand-edited status
  and a stale manifest pin;
- the manifest states the spec's status and rows as `spec/target-table.md`
  does;
- the cited physical records match their file digests, and their layout,
  DEF and LVS reference digests agree with the route that produced them;
- the netlist digests in the item-1 inventory are the ones the CPU flow
  recorded in `flow/evidence/`;
- the item-7 run matches the recorded route, extraction and directed suite.

No PDK and no simulator: the testbench cold starts are `local_only`, so
`--check` carries their committed outcome. The pinned `klt` comes from
`$KLT`, else `.venv-fv/bin/klt`.

Exits 0 when everything holds, 1 otherwise, including when `klt` itself fails.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import subprocess
import sys
from pathlib import Path

ITEMS = (1, 9, 10)
MANIFEST = "signoff/block-manifest.json"
REPORT = "signoff/tier-report.json"
ROUTED_SIM = "verification/evidence/cpu-routed.json"
SPEC = "spec/target-table.md"
HERE = Path(__file__).resolve().parent.parent
# Item-1 netlist -> the flow record that holds its digest.
NETLISTS = {
    "flow/netlists/adderless_core_synth.v": "flow/evidence/cpu-synth.json",
    "flow/netlists/adderless_core_hold.v": "flow/evidence/cpu-hold.json",
}


def load(root: Path, name: str) -> dict:
    return json.loads((root / name).read_text(encoding="utf-8"))


def klt_json(klt: str, root: Path, args: list[str]) -> tuple[int, dict]:
    """Run `klt signoff ARGS`; raise RuntimeError if it gave no verdict."""
    run = subprocess.run(
        [klt, "signoff", *args, "--format", "json"],
        cwd=root, capture_output=True, text=True,
    )
    # 0 and 3 are verdicts. Anything else means nothing was checked.
    if run.returncode not in (0, 3):
        raise RuntimeError(f"klt exited {run.returncode}: {run.stderr.strip()[-2000:]}")
    return run.returncode, json.loads(run.stdout)


def attestation_problems(klt: str, root: Path, item: int) -> list[str]:
    inventory = f"signoff/item{item}-inventory.json"
    envelope = f"signoff/envelopes/item{item}.json"
    code, result = klt_json(
        klt, root,
        ["--attest", str(item), "--inventory", inventory, "--check", envelope])
    if code == 0 and result["status"] == "match":
        return []
    problems = []
    for check in result.get("fresh", {}).get("attestation", {}).get("checks", []):
        if not check["passed"]:
            what = (check.get("path") or check.get("target")
                    or check.get("name") or check.get("role"))
            problems.append(f"item {item}: check failed: {what}")
            # A recorded-digest check names the files that differ here.
            problems += [f"item {item}: differs from its record: {m['path']}"
                         for m in check.get("mismatches", [])]
    for entry in result.get("drift", []):
        what = entry.get("check", {}).get("path") or entry["field"]
        problems.append(f"item {item}: {envelope} no longer reproduces: {what}")
    return problems or [f"item {item}: {envelope}: {result['status']} (exit {code})"]


def report_problems(klt: str, root: Path) -> list[str]:
    code, result = klt_json(klt, root, ["--manifest", MANIFEST, "--check", REPORT])
    if code == 0 and result["status"] == "match":
        return []
    problems = [
        f"{REPORT}: {entry['field']}: committed {entry.get('committed')!r:.80}, "
        f"fresh {entry.get('fresh')!r:.80}"
        for entry in result.get("drift", [])
    ]
    return problems or [f"{REPORT}: {result['status']} (exit {code})"]


def spec_rows(text: str) -> tuple[str, dict]:
    """The document status and the rows of the target table."""
    status = text.split("**Status:", 1)[1].split("**", 1)[0].strip()
    rows = {}
    for line in text.splitlines():
        cells = [cell.strip() for cell in line.strip().strip("|").split("|")]
        if line.startswith("|") and len(cells) == 6 and cells[0].isdigit():
            rows[cells[0]] = {"parameter": cells[1], "status": status}
    if not rows:
        raise ValueError(f"{SPEC}: no table rows found")
    return status, rows


def manifest_problems(root: Path) -> list[str]:
    manifest = load(root, MANIFEST)
    declared = manifest["specification"]
    status, rows = spec_rows((root / SPEC).read_text(encoding="utf-8"))
    problems = []
    if (declared["status"], declared["rows"]) != (status, rows):
        problems.append(f"{MANIFEST}: `specification` disagrees with {SPEC}")
    problems += physical_record_problems(root, manifest)
    return problems


def physical_record_problems(root: Path, manifest: dict) -> list[str]:
    pins = manifest["physical_record_sha256"]
    route = "flow/evidence/cpu-par.json"
    taps = "flow/evidence/cpu-tap-distance.json"
    control = "flow/evidence/cpu-supply-control.json"
    files = {route, taps, control, ROUTED_SIM}
    met = {str(row["id"]) for row in load(root, REPORT)["items"] if row["status"] == "met"}
    required = set()
    if "3" in met:
        required.add(taps)
    if "11" in met:
        required.add(control)
    for item in ("2", "3", "4", "11"):
        entries = manifest["evidence"].get(item, [])
        if isinstance(entries, dict):
            entries = [entries]
        cited = {entry["file"] for entry in entries}
        files.update(cited)
        if item in met:
            required.update(cited)

    # klt checks each citation's input pin independently. Compare the
    # physical reports it actually grades to the outputs of this CPU route.
    artifacts = load(root, route)["flow"].get("route_artifacts", {})
    problems = []
    for name in sorted(files):
        data = (root / name).read_bytes()
        if hashlib.sha256(data).hexdigest() != pins.get(name):
            problems.append(f"{name}: differs from its physical record pin in {MANIFEST}")
        record = json.loads(data)
        flow = record.get("flow", {})
        if name in required:
            if (flow or name == taps) and record.get("flow", record).get("verdict") != "PASS":
                problems.append(f"{name}: met item requires a passing flow verdict")
            if flow.get("step") == "lvs" and record["power_connectivity"]["status"] != "match":
                problems.append(f"{name}: met item requires matching supply connectivity")
        if flow.get("verdict") == "BLOCKED":
            continue  # no measured input
        if flow.get("step") in ("drc", "lvs", "erc"):
            routed_gds_hash = "sha256:" + artifacts["adderless_core.gds"]
            if record["provenance"]["input"]["content_hash"] != routed_gds_hash:
                problems.append(f"{name}: input differs from the routed GDS")
        if name == taps and record["def_sha256"] != artifacts["adderless_core.def"]:
            problems.append(f"{name}: placement differs from the routed DEF")
        # The control uses a modified GDS but the same LVS reference.
        if flow.get("step") in ("lvs", "control"):
            if record["environment"]["reference_sha256"] != artifacts["adderless_core.v"]:
                problems.append(f"{name}: reference differs from the routed netlist")
    return problems


def netlist_problems(root: Path) -> list[str]:
    derived = {entry["path"]: entry["recorded"]["derived_sha256"]
               for entry in load(root, "signoff/item1-inventory.json")["derived"]}
    if set(derived) != set(NETLISTS):
        return ["signoff/item1-inventory.json: derived netlists differ from "
                "the ones check_signoff.py binds to flow records"]
    return [
        f"signoff/item1-inventory.json: {netlist} digest is not the one in {record}"
        for netlist, record in NETLISTS.items()
        if derived[netlist] != load(root, record)["netlist_sha256"]
    ]


def routed_simulation_problems(root: Path) -> list[str]:
    """A new routed build or changed bench invalidates the previous simulation."""
    entry = load(root, MANIFEST)["evidence"]["7"]
    if entry.get("file") != ROUTED_SIM or entry.get("require_sdf_delay_complete") is not True:
        return ["item 7: expected the routed simulation with complete delay annotation"]
    evidence = load(root, ROUTED_SIM)
    run = evidence["routed_simulation"]
    par = load(root, "flow/evidence/cpu-par.json")["flow"]
    files = ("adderless_core.def", "adderless_core.v")
    problems = []
    if not any(row["id"] == 7 and row["status"] == "met" for row in load(root, REPORT)["items"]):
        problems.append("item 7: the grader must accept the routed simulation")
    if par["verdict"] != "PASS" or run["route_artifacts"] != {
            f: par["route_artifacts"][f] for f in files}:
        problems.append("item 7: simulation and cpu-par.json name different routes")
    sta = load(root, "flow/evidence/cpu-sta-extracted.json")
    rc = sta["rc_conditions"][run["rc_corner"]]
    if (run["spef_content_sha256"] != rc["spef_content_sha256"] or
            run["rc_rules_sha256"] != rc["rules_sha256"] or
            run["clock_period_ns"] != sta["clock_period_ns"]):
        problems.append("item 7: extraction or clock differs from cpu-sta-extracted.json")
    sdf = evidence["environment"]["sdf"]
    if sdf["file"]["sha256"] != "sha256:" + evidence["provenance"]["sdf_sha256"]:
        problems.append("item 7: annotated SDF differs from its provenance")
    wires = sdf["interconnect_delays"]
    if not 0 < wires["non_zero"] <= wires["total"] or wires["unclassified"]:
        problems.append("item 7: missing classified, nonzero routed wire delays")
    expected = load(root, "verification/evidence/cpu-mapped.json")["tests"]
    if sorted(t["name"] for t in expected) != sorted(t["name"] for t in evidence["tests"]
                                                      if t["status"] == "passed"):
        problems.append("item 7: directed test results differ from the full mapped suite")
    # klt fingerprints the HDL sources. The Python bench and its cases are
    # imported at runtime and fingerprinted by the simulation runner.
    hdl = {s["path"]: s["sha256"] for s in evidence["environment"]["sources"]
           if s["scope"] == "repo"}
    digests = {p: hdl[p] for p in ("rtl/adderless_cpu.v", "verification/tb_cpu.v")}
    for name in ("test_cpu", "cpu_bench"):
        digests[f"verification/{name}.py"] = run[name + "_sha256"]
    for path, digest in digests.items():
        if hashlib.sha256((root / path).read_bytes()).hexdigest() != digest:
            problems.append(f"item 7: {path} differs from the routed simulation")
    return problems


def check(klt: str, root: Path) -> list[str]:
    problems = []
    try:
        problems += manifest_problems(root)
        problems += netlist_problems(root)
        problems += routed_simulation_problems(root)
        for item in ITEMS:
            problems += attestation_problems(klt, root, item)
        problems += report_problems(klt, root)
    except (OSError, ValueError, KeyError, IndexError, RuntimeError) as exc:
        problems.append(f"could not check: {type(exc).__name__}: {exc}")
    return problems


def klt_path() -> str:
    return os.path.abspath(os.environ.get("KLT") or HERE / ".venv-fv" / "bin" / "klt")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--root", type=Path, default=HERE, help="tree to check")
    root = parser.parse_args().root
    klt = klt_path()
    if not Path(klt).is_file():
        print(f"FAIL: no klt at {klt}; run `make signoff-check`", file=sys.stderr)
        return 1
    problems = check(klt, root)
    for line in problems:
        print(f"FAIL: {line}", file=sys.stderr)
    print("RESULT:", "FAIL" if problems else "PASS (signoff record reproduces)")
    return 1 if problems else 0


if __name__ == "__main__":
    raise SystemExit(main())

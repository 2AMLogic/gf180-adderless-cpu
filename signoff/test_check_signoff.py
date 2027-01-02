#!/usr/bin/env python3
"""Show that `check_signoff.py` fails when it should.

Each case changes a temporary copy of the tracked files and runs the check on
it. The unchanged copy has to pass, and each changed one has to fail and name
what changed. Needs the pinned `klt` (`$KLT`, else `.venv-fv/bin/klt`).
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from check_signoff import klt_json, klt_path

ROOT = Path(__file__).resolve().parent.parent
CHECK = ROOT / "signoff" / "check_signoff.py"
REPORT = "signoff/tier-report.json"


def one_byte(path: Path) -> None:
    path.write_bytes(path.read_bytes() + b"\n")


def replace(old: str, new: str):
    def edit(path: Path) -> None:
        text = path.read_text(encoding="utf-8")
        if old not in text:
            raise AssertionError(f"{path.name}: no {old!r} to replace")
        path.write_text(text.replace(old, new, 1), encoding="utf-8")

    return edit


def set_status(item: int, status: str):
    def edit(path: Path) -> None:
        report = json.loads(path.read_text(encoding="utf-8"))
        row = next(r for r in report["items"] if r["id"] == item)
        assert row["status"] != status
        row["status"] = status
        path.write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")

    return edit


def drop_delay(path: Path) -> None:
    report = json.loads(path.read_text())
    report["environment"]["sdf"]["dropped"]["iopath_bus_bit_modpath"] = {"count": 1}
    path.write_text(json.dumps(report))


def substitute_sdf(path: Path) -> None:
    report = json.loads(path.read_text())
    other = "0" * 64
    report["provenance"]["sdf_sha256"] = other
    report["environment"]["sdf"]["file"]["sha256"] = "sha256:" + other
    path.write_text(json.dumps(report, indent=2) + "\n")


def edit_json(change):
    def edit(path: Path) -> None:
        doc = json.loads(path.read_text(encoding="utf-8"))
        change(doc)
        path.write_text(json.dumps(doc, indent=2) + "\n", encoding="utf-8")

    return edit


def uncite(match: str):
    """Drop item 5's citations whose file name contains `match`."""
    def change(doc):
        kept = [e for e in doc["evidence"]["5"] if match not in e["file"]]
        assert len(kept) < len(doc["evidence"]["5"])
        doc["evidence"]["5"] = kept

    return edit_json(change)


def setup_miss(doc):
    doc["corners"][0]["worst_setup_path"]["slack_ns"] = -0.1


def hold_miss(doc):
    doc["corners"][0]["worst_hold_path"]["slack_ns"] = -0.1


def late_release(doc):
    view = doc["rc_conditions"]["max"]["views"][0]["clock_slew_pass"]
    view["ss_125C_4v50"]["data_oe_release"]["arrival_ns"] = 4.6


def unconstrained(doc):
    ends = doc["corners"][0]["constraint_completeness"]["unconstrained_endpoints"]
    ends.update(count=2, sample=["_2065_/D", "_1_/D"])


def partial_spef(doc):
    doc["corners"][0]["spef_annotation"]["annotation_complete"] = False


def other_def(doc):
    doc["provenance"]["input"]["content_hash"] = "sha256:" + "0" * 64


def other_netlist(doc):
    doc["environment"]["sources"][0]["sha256"] = "0" * 64


def edit_erc(change):
    """Edit the ERC record and re-pin it, so that only the supply-spec check
    can object to the edit."""
    def edit(path: Path) -> None:
        edit_json(change)(path)
        digest = hashlib.sha256(path.read_bytes()).hexdigest()
        edit_json(lambda d: d["physical_record_sha256"].update({ERC: digest}))(
            path.parents[2] / MANIFEST)

    return edit


ROUTE = "flow/evidence/cpu-par.json"
ERC = "flow/evidence/cpu-erc.json"
STA_MAX = "verification/evidence/corner/sta-max-0.01-0.1.json"
STA_MIN = "verification/evidence/corner/sta-min-0.05-1.0.json"
AGREEMENT = "verification/evidence/corner/agreement.json"
MANIFEST = "signoff/block-manifest.json"

# (name, file to change, change, text the failure must contain)
CASES = [
    ("RTL, one byte", "rtl/adderless_core.v", one_byte, "rtl/adderless_core.v"),
    ("netlist, one byte", "flow/netlists/adderless_core_hold.v", one_byte,
     "adderless_core_hold.v"),
    ("testbench, one byte", "verification/test_cpu.py", one_byte,
     "verification/test_cpu.py"),
    ("bench dependency, one byte", "verification/cpu_bench.py", one_byte,
     "verification/cpu_bench.py"),
    ("shared klt parser, one byte", "flow/flow_smoke.py", one_byte,
     "item 9: signoff/envelopes/item9.json no longer reproduces: flow/flow_smoke.py"),
    ("physical runner, one byte", "flow/flow_physical.py", one_byte,
     "item 9: signoff/envelopes/item9.json no longer reproduces: flow/flow_physical.py"),
    ("equivalence record, one byte", "flow/evidence/cpu-equiv.json", one_byte,
     "item 9: signoff/envelopes/item9.json no longer reproduces: flow/evidence/cpu-equiv.json"),
    ("mismatched SDF", "verification/evidence/cpu-routed.json",
     replace('"sdf_sha256": "', '"sdf_sha256": "0'), "annotated SDF differs"),
    ("SDF cell delay dropped", "verification/evidence/cpu-routed.json",
     drop_delay, "items.6.status"),
    ("different SDF, same source set", "verification/evidence/cpu-routed.json",
     substitute_sdf, "cpu-routed.json: differs from its physical record pin"),
    ("route replaced", "flow/evidence/cpu-par.json",
     replace('"adderless_core.def": "', '"adderless_core.def": "0'), "different routes"),
    ("license, one byte", "LICENSE", one_byte, "LICENSE"),
    ("stale klt pin", "signoff/item9-inventory.json",
     replace('"klt": "', '"klt": "stale-'), "check failed: tool_version"),
    ("flow netlist digest changed", "flow/evidence/cpu-hold.json",
     replace('"netlist_sha256": "', '"netlist_sha256": "0'), "cpu-hold.json"),
    ("supply control, one byte", "flow/evidence/cpu-supply-control.json", one_byte,
     "differs from its physical record pin"),
    ("ERC spec path removed", ERC, edit_erc(lambda d: d.pop("spec")),
     "cpu-erc.json: names no supply spec"),
    ("ERC spec file missing", ERC,
     edit_erc(lambda d: d.update(spec="flow/request-erc-absent.json")),
     "supply spec flow/request-erc-absent.json is not a file in the repository"),
    ("ERC spec outside the repository", ERC,
     edit_erc(lambda d: d.update(spec=str(ROOT / "flow/request-erc-cpu.json"))),
     "flow/request-erc-cpu.json is not a file in the repository"),
    ("ERC spec, one byte", "flow/request-erc-cpu.json", one_byte,
     "supply spec flow/request-erc-cpu.json differs from the one ERC read"),
    ("LVS supplies unchecked", "flow/evidence/cpu-lvs.json",
     replace('"power_connectivity": {\n    "status": "match"',
             '"power_connectivity": {\n    "status": "unchecked"'),
     "met item requires matching supply connectivity"),
    ("route reports a different GDS", "flow/evidence/cpu-par.json",
     replace('"adderless_core.gds": "', '"adderless_core.gds": "0'),
     "cpu-drc.json: input differs from the routed GDS"),
    ("report: unmet item marked met", REPORT, set_status(2, "met"),
     "items.1.status"),
    ("report: met item marked unmet", REPORT, set_status(1, "unmet"),
     "items.0.status"),
    ("report missing", REPORT, Path.unlink, "could not check"),
    ("spec status changed", "spec/target-table.md",
     replace("**Status: RATIFIED**", "**Status: proposed**"),
     "spec/target-table.md"),
    ("item 5: no STA cited", MANIFEST, uncite("/sta-"),
     "sta-max-0.01-0.1.json is not cited"),
    ("item 5: no functional run cited", MANIFEST, uncite("agreement"),
     "agreement.json is not cited"),
    ("item 5: one RC/load/slew missing", MANIFEST, uncite("sta-min-0.05-1.0"),
     "sta-min-0.05-1.0.json is not cited"),
    ("item 5: one corner missing", STA_MAX,
     edit_json(lambda d: d["corners"].pop()), "timing BLOCKED: views returned"),
    ("item 5: max-RC setup miss", STA_MAX, edit_json(setup_miss),
     "timing FAIL: ss_n40C_4v50: worst_setup_path"),
    ("item 5: min-RC hold miss", STA_MIN, edit_json(hold_miss),
     "timing FAIL: ss_n40C_4v50: worst_hold_path"),
    ("item 5: late max-RC OUT release", "flow/evidence/cpu-sta-extracted.json",
     edit_json(late_release), "data_oe released 4.6 ns"),
    ("item 5: another unconstrained endpoint", STA_MAX,
     edit_json(unconstrained), "constraint completeness incomplete"),
    ("item 5: partial SPEF annotation", STA_MAX, edit_json(partial_spef),
     "SPEF annotation incomplete"),
    ("item 5: STA of another route", STA_MAX, edit_json(other_def),
     "times a different routed DEF"),
    ("item 5: simulation of another route", AGREEMENT, edit_json(other_netlist),
     "simulates a different routed netlist"),
    ("item 5: agreement program changed", "verification/agreement/suite.json",
     one_byte, "the bench, programs or traces have changed"),
    ("item 8: report edited", "signoff/characterization.json", one_byte,
     "signoff/characterization.json"),
    ("item 8: bench attestation changed", "signoff/envelopes/item9.json", one_byte,
     "item 8: check failed: signoff/envelopes/item9.json"),
    ("item 8: cited comparison edited", "measurements/adder-ref-comparison.json",
     one_byte, "measurements/adder-ref-comparison.json"),
    ("item 8: missing spec row", "signoff/characterization.json",
     edit_json(lambda d: d["spec_rows"].pop()), "characterization rows differ"),
    ("item 8: wrong path for Fmax", "signoff/characterization.json",
     edit_json(lambda d: d["views"][0]["limiting_path"].update(endpoint="_2053_/D")),
     "path does not support the Fmax estimate"),
    ("item 8: other corner's power", "signoff/item8-inventory.json",
     replace("corners.0.estimated_power_mw", "corners.1.estimated_power_mw"),
     "inventory differs from the report"),
    ("item 8: another route", "verification/evidence/corner/sta-characterization.json",
     edit_json(other_def), "STA must use the recorded DEF"),
    ("item 6: target table edited", "spec/target-table.md", one_byte,
     "items.5.reason: committed None, fresh 'stale_evidence'"),
    ("item 6: statement edited", "signoff/item6-statement.json", one_byte,
     "items.5.reason: committed None, fresh 'stale_evidence'"),
]


def grade(change) -> dict:
    """Grade a changed copy of the manifest against the unchanged tree."""
    with tempfile.TemporaryDirectory(dir=ROOT / "signoff") as tmp:
        path = Path(tmp) / "manifest.json"
        path.write_text((ROOT / MANIFEST).read_text(encoding="utf-8"), encoding="utf-8")
        change(path)
        _, report = klt_json(klt_path(), ROOT, ["--manifest", str(path)])
        return {row["id"]: row for row in report["items"]}


def complete_route(path: Path) -> None:
    """Cite, for item 11 only, a copy of the P&R record with status `ok`."""
    record = json.loads((ROOT / ROUTE).read_text(encoding="utf-8"))
    record["status"] = "ok"
    copy = path.with_name("cpu-par-ok.json")
    copy.write_text(json.dumps(record), encoding="utf-8")

    def cite(doc):
        part, = (e for e in doc["evidence"]["11"] if e["file"] == ROUTE)
        part["file"] = str(copy.relative_to(ROOT))

    edit_json(cite)(path)


def grader_controls() -> int:
    """What the grader refuses by itself, without check_signoff.py."""
    failures = 0
    for name, change in [("no STA", uncite("/sta-")),
                         ("no functional run", uncite("agreement"))]:
        row = grade(change)[5]
        ok = row["status"] == "unmet"
        print(f"{'ok' if ok else 'FAIL'}: grader, item 5 with {name}: "
              f"{row['status']}, {row['reason']}")
        failures += not ok
    # The route's `ok_partial` is all that keeps item 11 unmet: with the same
    # ERC and LVS records and a route status of `ok`, the grader accepts it.
    row = grade(complete_route)[11]
    ok = row["status"] == "met"
    print(f"{'ok' if ok else 'FAIL'}: grader, item 11 with a complete route: "
          f"{row['status']}, {row['reason']}")
    return failures + (not ok)


def run_case(files: list[str], target: str | None, change) -> tuple[int, str]:
    with tempfile.TemporaryDirectory() as tmp:
        copy = Path(tmp)
        for name in files:
            (copy / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy(ROOT / name, copy / name)
        # klt binds tracked files only, so the copy needs an index.
        subprocess.run(["git", "init", "--quiet", tmp], check=True)
        subprocess.run(["git", "-C", tmp, "add", "--all", "--force"], check=True)
        if target:
            change(copy / target)
        env = dict(os.environ, KLT=os.path.abspath(
            os.environ.get("KLT") or ROOT / ".venv-fv" / "bin" / "klt"))
        run = subprocess.run(
            [sys.executable, str(CHECK), "--root", tmp],
            capture_output=True, text=True, env=env)
        return run.returncode, run.stdout + run.stderr


def main() -> int:
    files = subprocess.run(
        ["git", "-C", str(ROOT), "ls-files", "-z", "--", ".",
         ":!.loom", ":!.claude", ":!.codex", ":!.agents"],
        check=True, capture_output=True, text=True).stdout.split("\0")
    files = [f for f in files if f and (ROOT / f).is_file()
             and not (ROOT / f).is_symlink()]
    # Grade the passing mapped suite in place of the routed one. Remove the
    # positive report's pin so the negative result specifically tests SDF.
    with tempfile.TemporaryDirectory(dir=ROOT / "signoff") as tmp:
        manifest = json.loads((ROOT / "signoff/block-manifest.json").read_text())
        manifest["evidence"]["7"] = {"file": "verification/evidence/cpu-mapped.json",
                                     "require_sdf_delay_complete": True}
        path = Path(tmp) / "zero-delay.json"
        path.write_text(json.dumps(manifest))
        _, report = klt_json(klt_path(), ROOT, ["--manifest", str(path)])
        row = next(row for row in report["items"] if row["id"] == 7)
        if (row["status"], row["reason"]) != ("unmet", "not_post_layout"):
            print(f"FAIL: zero-delay substitution: {row['status']}, {row['reason']}")
            return 1
        print("ok: zero-delay substitution grades unmet / not_post_layout")
    failures = grader_controls()
    code, out = run_case(files, None, None)
    ok = code == 0
    print(f"{'ok' if ok else 'FAIL'}: unchanged copy passes")
    if not ok:
        print(out)
        return 1
    for name, target, change, expected in CASES:
        code, out = run_case(files, target, change)
        ok = code == 1 and expected in out
        print(f"{'ok' if ok else 'FAIL'}: {name}")
        if not ok:
            failures += 1
            print(out)
    print("RESULT:", "FAIL" if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())

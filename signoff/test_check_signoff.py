#!/usr/bin/env python3
"""Show that `check_signoff.py` fails when it should.

Each case changes a temporary copy of the tracked files and runs the check on
it. The unchanged copy has to pass, and each changed one has to fail and name
what changed. Needs the pinned `klt` (`$KLT`, else `.venv-fv/bin/klt`).
"""

from __future__ import annotations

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


# (name, file to change, change, text the failure must contain)
CASES = [
    ("RTL, one byte", "rtl/adderless_core.v", one_byte, "rtl/adderless_core.v"),
    ("netlist, one byte", "flow/netlists/adderless_core_hold.v", one_byte,
     "adderless_core_hold.v"),
    ("testbench, one byte", "verification/test_cpu.py", one_byte,
     "verification/test_cpu.py"),
    ("bench dependency, one byte", "verification/cpu_bench.py", one_byte,
     "verification/cpu_bench.py"),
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
]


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
    failures = 0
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

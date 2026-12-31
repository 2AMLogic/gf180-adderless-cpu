"""Bind the CPU characterization to its reviewed evidence."""

from __future__ import annotations

import argparse
import hashlib
import json
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
REPORT = "signoff/characterization.json"
INVENTORY = "signoff/item8-inventory.json"


def read(root: Path, path: str) -> dict:
    return json.loads((root / path).read_text(encoding="utf-8"))


def inventory(report: dict) -> dict:
    records = report["records"]
    citations = {row["row"]: [records[key]["file"] for key in row["evidence"]]
                 for row in report["spec_rows"]}
    sta = records["characterization_sta"]["file"]
    area = records["area_measurement"]["file"]
    metrics = {}
    for i, view in enumerate(report["views"]):
        metrics[view["corner"]] = {
            "fmax": {"envelope": sta, "field": f"corners.{i}.fmax_mhz"},
            "area": {"envelope": area, "field": "core_area_mm2"},
            "power": {"envelope": sta, "field": f"corners.{i}.estimated_power_mw"},
        }
    return {
        "schema_version": 1, "kind": "t1-attestation-inventory", "t1_item": 8,
        "description": "Eleven ratified rows, including misses and incomplete checks. "
                       "Five routed STA frequency and power estimates and the measured core outline. "
                       "Freshness checks bind the reviewed record bytes.",
        "report": REPORT, "spec_rows": list(citations), "citations": citations,
        "envelope_checks": {rec["file"]: {"argv": ["python3", "signoff/characterization.py",
                                                   "--check-record", key]}
                            for key, rec in records.items()},
        "external_records": [rec["file"] for rec in records.values() if rec.get("external")],
        "corners": list(metrics), "metrics": metrics,
    }


def view_problems(report: dict, sta: dict, area_mm2: float, matrix: list[list[dict]],
                  corners: list[str]) -> list[str]:
    """Reconcile the published numbers with the STA matrix and its eligible paths."""
    groups = [report["views"], sta["corners"], *matrix]
    if any([view["corner"] for view in group] != corners for group in groups):
        return ["item 8: expected the five DR-0006 views in binding order"]
    period = sta["clock_targets"]["clocks"][0]["period_ns"]
    problems = []
    for i, (view, reading) in enumerate(zip(report["views"], sta["corners"])):
        path = reading["port_paths"]["ack"]["setup"]
        minimum_period = period - path["slack_ns"]
        # report_fmax_metric rounds to four decimals. The port path must
        # reproduce it even when a borrowing latch has zero setup slack.
        if (path["status"] != "ok" or path["check_type"] != "output_setup" or path["endpoint"] != "ack"
                or minimum_period <= 0 or round(1000 / minimum_period, 4) != reading["fmax_mhz"]
                or view["limiting_path"] != {k: path[k] for k in ("startpoint", "endpoint", "slack_ns")}):
            problems.append(f"item 8: {view['corner']} path does not support the Fmax estimate")
        fmax = min(group[i]["fmax_mhz"] for group in matrix)
        power = max(group[i]["estimated_power_mw"] for group in matrix)
        basis = reading["power_basis"]
        measured = (reading["fmax_mhz"], reading["estimated_power_mw"])
        published = (view["fmax_mhz"], view["estimated_power_mw"])
        if (published != measured or measured != (fmax, power)
                or view["core_area_mm2"] != area_mm2
                or (basis["activity_source"], basis["parasitics"]) != ("engine_default", "spef_annotated")):
            problems.append(f"item 8: {view['corner']} metrics differ from the characterized records")
    slowest = min(report["views"], key=lambda v: v["fmax_mhz"])
    if report["limiting_corner"] != slowest["corner"]:
        problems.append("item 8: incorrect limiting corner")
    return problems


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--check-record", metavar="KEY")
    modes.add_argument("--write-inventory", action="store_true")
    args = parser.parse_args()
    report = read(ROOT, REPORT)
    if args.write_inventory:
        (ROOT / INVENTORY).write_text(json.dumps(inventory(report), indent=2) + "\n",
                                      encoding="utf-8")
        return 0
    rec = report["records"][args.check_record]
    with (ROOT / rec["file"]).open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != rec["sha256"]:
            print(f"{rec['file']}: differs from its characterization digest")
            return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
"""Compare two actually validated runs; never synthesize benchmark or quality scores."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from common import load_json, save_json, utc_now

METRICS = (
    "contract_field_count",
    "contract_field_nonempty_count",
    "note_count",
    "evidence_count",
    "valid_evidence_count",
    "valid_evidence_rate",
    "evidence_bearing_note_count",
    "anchored_evidence_bearing_note_count",
    "anchored_note_rate",
    "unresolved_note_count",
    "section_count",
)


def numeric_delta(before: Any, after: Any) -> float | int | None:
    if isinstance(before, (int, float)) and isinstance(after, (int, float)):
        return after - before
    return None


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", required=True, help="Baseline output directory with validation_report.json")
    parser.add_argument("--enhanced", required=True, help="Enhanced output directory with validation_report.json")
    parser.add_argument("--destination", required=True, help="Path for comparison.json")
    args = parser.parse_args()
    baseline_dir = Path(args.baseline)
    enhanced_dir = Path(args.enhanced)
    baseline_report = load_json(baseline_dir / "validation_report.json")
    enhanced_report = load_json(enhanced_dir / "validation_report.json")

    if baseline_report.get("case_id") != enhanced_report.get("case_id"):
        parser.error("Runs have different case_id values; only identical cases are comparable")
    for label, report in (("baseline", baseline_report), ("enhanced", enhanced_report)):
        if report.get("ok") is not True or report.get("final_check") is not True:
            parser.error(f"{label} run lacks a passing final validation report")
    baseline_manifest = load_json(baseline_dir / "run_manifest.json")
    enhanced_manifest = load_json(enhanced_dir / "run_manifest.json")
    for key in ("input_case_sha256", "task_sha256"):
        if baseline_manifest.get(key) != enhanced_manifest.get(key):
            parser.error(f"Runs are not comparable: {key} differs")
    baseline_materials = sorted(item.get("sha256", "") for item in baseline_manifest.get("materials", []))
    enhanced_materials = sorted(item.get("sha256", "") for item in enhanced_manifest.get("materials", []))
    if baseline_materials != enhanced_materials:
        parser.error("Runs are not comparable: source material hashes differ")
    baseline_metrics = baseline_report.get("metrics", {})
    enhanced_metrics = enhanced_report.get("metrics", {})
    comparison = {
        "case_id": enhanced_report.get("case_id"),
        "created_at": utc_now(),
        "baseline_path": str(baseline_dir.resolve()),
        "enhanced_path": str(enhanced_dir.resolve()),
        "machine_metrics": {},
        "efficiency": {},
        "human_review": {
            "status": "required",
            "criteria": [
                "scientific correctness and claim strength",
                "task completion and coverage of requested fields",
                "section alignment and preservation of limitations",
                "usability of notes in a subsequent research task",
            ],
            "note": "No human quality score is inferred from machine metrics.",
        },
    }
    for metric in METRICS:
        before = baseline_metrics.get(metric)
        after = enhanced_metrics.get(metric)
        comparison["machine_metrics"][metric] = {
            "baseline": before,
            "enhanced": after,
            "delta": numeric_delta(before, after),
        }

    for label, directory in (("baseline", baseline_dir), ("enhanced", enhanced_dir)):
        manifest_path = directory / "run_manifest.json"
        if manifest_path.exists():
            manifest = load_json(manifest_path)
            comparison["efficiency"][label] = {
                "elapsed_seconds": manifest.get("elapsed_seconds"),
                "completed_at": manifest.get("completed_at"),
            }
        else:
            comparison["efficiency"][label] = {"elapsed_seconds": None, "completed_at": None}
    before_time = comparison["efficiency"]["baseline"]["elapsed_seconds"]
    after_time = comparison["efficiency"]["enhanced"]["elapsed_seconds"]
    comparison["efficiency"]["elapsed_seconds_delta"] = numeric_delta(before_time, after_time)
    if before_time is None or after_time is None:
        comparison["efficiency"]["limitation"] = "At least one run lacks measured elapsed_seconds; no efficiency improvement is claimed."
    save_json(args.destination, comparison)
    print(json.dumps(comparison, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

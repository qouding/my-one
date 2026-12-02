#!/usr/bin/env python3
"""Merge original contract answers, finalize provenance, render, and validate once."""
from __future__ import annotations

import argparse
import datetime as dt
import json
import subprocess
import sys
import time
from pathlib import Path

from common import (
    audit_value, contract_fields, load_json, output_contract, save_json,
    set_audit_value, utc_now,
)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument("--answers", help="JSON object containing original output_contract fields")
    parser.add_argument("--status", choices=("success", "partial", "unable_to_judge", "blocked"), required=True)
    parser.add_argument("--reason", default="")
    parser.add_argument("--uncertainties", help="JSON array replacing current uncertainty records")
    parser.add_argument("--field-notes", help="JSON object mapping contract fields to note ID arrays")
    parser.add_argument("--extracted", action="append", default=[])
    parser.add_argument("--timeout-seconds", type=float, default=120, help="Cap for rendering plus validation")
    args = parser.parse_args()
    started_clock = time.monotonic()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    # Invalidate any earlier passing report before answers or status are changed.
    save_json(output / "validation_report.json", {
        "ok": False, "final_check": True, "require_success": args.status == "success",
        "validated_at": utc_now(), "errors": ["Finalization in progress; previous report is invalid"], "warnings": [],
    })

    def fail_report(message: str, code: int = 2) -> int:
        save_json(output / "validation_report.json", {
            "ok": False, "final_check": True, "require_success": args.status == "success",
            "validated_at": utc_now(), "errors": [message], "warnings": [],
        })
        print(message, file=sys.stderr)
        return code

    def remaining() -> float:
        return max(1.0, args.timeout_seconds - (time.monotonic() - started_clock))

    case = load_json(args.case)
    fields = contract_fields(output_contract(case))
    result = load_json(output / "result.json")
    if not isinstance(result, dict):
        parser.error("result.json must contain an object; rerun scaffold_case.py")

    if args.answers:
        answers = load_json(args.answers)
        if not isinstance(answers, dict):
            parser.error("--answers must contain a JSON object")
        unknown = sorted(set(answers) - set(fields))
        if unknown:
            parser.error(f"Answers contain fields not declared by output_contract: {unknown}")
        for key, value in answers.items():
            if key != "case_id":
                result[key] = value

    uncertainties = audit_value(result, "uncertainties", fields)
    if args.uncertainties:
        uncertainties = load_json(args.uncertainties)
        if not isinstance(uncertainties, list):
            parser.error("--uncertainties must contain a JSON array")
    if not isinstance(uncertainties, list):
        uncertainties = []
    if args.status == "success":
        for item in uncertainties:
            if isinstance(item, dict) and item.get("kind") == "incomplete_reading":
                item["status"] = "resolved"
                item["statement"] = "Reading and task completion were marked complete by the agent; see evidence and validation report."
    reason = args.reason or (
        "Contract answers and evidence notes completed; see validation_report.json."
        if args.status == "success" else "Incomplete or blocked; see uncertainties and validation_report.json."
    )
    set_audit_value(result, "status", args.status, fields)
    set_audit_value(result, "status_reason", reason, fields)
    set_audit_value(result, "uncertainties", uncertainties, fields)
    if args.field_notes:
        mapping = load_json(args.field_notes)
        if not isinstance(mapping, dict):
            parser.error("--field-notes must contain a JSON object")
        set_audit_value(result, "field_notes", mapping, fields)
    if "result" not in fields:
        result["result"] = {"notes": "notes.jsonl", "readable_notes": "notes.md",
                            "evidence": "evidence.jsonl", "section_map": "section_map.json"}
    changes = audit_value(result, "change_records", fields)
    if not isinstance(changes, list):
        changes = []
    changes.append({"timestamp": utc_now(), "actor": "agent", "action": "finalize_case",
                    "details": f"Merged contract answers and set status={args.status}."})
    set_audit_value(result, "change_records", changes, fields)
    save_json(output / "result.json", result)

    manifest_path = output / "run_manifest.json"
    manifest = load_json(manifest_path) if manifest_path.exists() else {}
    completed = utc_now()
    manifest["completed_at"] = completed
    started = manifest.get("started_at")
    if started:
        try:
            start_dt = dt.datetime.fromisoformat(str(started).replace("Z", "+00:00"))
            end_dt = dt.datetime.fromisoformat(completed.replace("Z", "+00:00"))
            manifest["elapsed_seconds"] = round((end_dt - start_dt).total_seconds(), 3)
        except ValueError:
            manifest["elapsed_seconds"] = None
    manifest.setdefault("commands", []).append(["finalize_case.py", "--status", args.status])
    save_json(manifest_path, manifest)

    script_dir = Path(__file__).resolve().parent
    try:
        rendered = subprocess.run([sys.executable, str(script_dir / "render_notes.py"), "--output", str(output)],
                                  capture_output=True, text=True, check=False, timeout=min(30, remaining()))
    except subprocess.TimeoutExpired:
        return fail_report("Rendering exceeded the finalization time budget")
    if rendered.returncode != 0:
        return fail_report("Rendering failed: " + (rendered.stderr.strip() or rendered.stdout.strip()), rendered.returncode or 2)
    command = [sys.executable, str(script_dir / "validate_output.py"), "--case", args.case,
               "--output", str(output), "--final"]
    if args.status == "success":
        command.append("--require-success")
    for directory in args.extracted:
        command.extend(["--extracted", directory])
    try:
        validated = subprocess.run(command, capture_output=True, text=True, check=False, timeout=remaining())
    except subprocess.TimeoutExpired:
        return fail_report("Validation exceeded the finalization time budget")
    print(validated.stdout)
    if validated.stderr:
        print(validated.stderr, file=sys.stderr)
    return validated.returncode


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Validate result.json before submission; never repair missing answers by guessing."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from run_case import contract_fields, load_json  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--result", default="/app/output/result.json")
    ap.add_argument("--input-dir", default="/input")
    ap.add_argument("--parse", default="/app/work/parse.json")
    args = ap.parse_args()
    issues = []
    try:
        result = json.loads(Path(args.result).read_text(encoding="utf-8"))
    except Exception as exc:
        print(f"INVALID: cannot read result JSON: {exc}", file=sys.stderr)
        return 2

    input_dir = Path(args.input_dir)
    case = load_json(input_dir / "case.json")
    try:
        task_text = (input_dir / "task.md").read_text(encoding="utf-8")
    except Exception:
        task_text = ""
    fields = contract_fields(case, task_text)
    status = result.get("status")
    for key in ("case_id", "status", "sources", "uncertainty", "change_log"):
        if key not in result:
            issues.append(f"missing envelope key: {key}")
    if status not in ("success", "partial", "failed", "unanswerable"):
        issues.append("invalid status")
    if status in ("partial", "failed", "unanswerable") and not result.get("status_reason"):
        issues.append("non-success status requires status_reason")
    if not result.get("change_log"):
        issues.append("change_log must not be empty")

    contract = result.get("output_contract")
    if fields and not isinstance(contract, dict):
        issues.append("output_contract must be an object")
        contract = {}
    missing, without_evidence = [], []
    for field in fields:
        if field not in result:
            issues.append(f"requested field is not exposed at top level: {field}")
        if field not in contract:
            issues.append(f"requested field missing from output_contract: {field}")
        value = result.get(field, contract.get(field))
        if value in (None, "", []):
            missing.append(field)
        elif not (result.get("evidence", {}).get(field)):
            without_evidence.append(field)

    uncertainty_text = json.dumps(result.get("uncertainty", []), ensure_ascii=False)
    if status == "success":
        if missing:
            issues.append("success with empty requested fields: " + ", ".join(missing))
        if without_evidence:
            issues.append("success with answers lacking evidence: " + ", ".join(without_evidence))
    elif status == "partial":
        unexplained = [f for f in missing if f not in uncertainty_text]
        if unexplained:
            issues.append("partial fields not explained in uncertainty: " + ", ".join(unexplained))

    # If a block_id is supplied, it must resolve to a real extracted block.
    try:
        parsed = json.loads(Path(args.parse).read_text(encoding="utf-8"))
        known_ids = {b.get("id") for b in parsed.get("blocks", [])}
        for field, loc in (result.get("evidence") or {}).items():
            if not isinstance(loc, dict):
                issues.append(f"evidence.{field} must be an object")
                continue
            page = loc.get("page")
            if not isinstance(page, int) or page < 1:
                issues.append(f"evidence.{field}.page must be a positive integer")
            block_id = loc.get("block_id")
            if block_id and block_id not in known_ids:
                issues.append(f"evidence.{field}.block_id does not exist: {block_id}")
    except FileNotFoundError:
        if status == "success":
            issues.append("success requires the supporting parse.json")
    except Exception as exc:
        issues.append(f"cannot validate evidence against parse.json: {exc}")

    if issues:
        print("INVALID")
        for issue in issues:
            print("- " + issue)
        return 2
    print(json.dumps({"valid": True, "status": status, "requested_fields": len(fields),
                      "missing_fields": missing, "answers_without_evidence": without_evidence},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

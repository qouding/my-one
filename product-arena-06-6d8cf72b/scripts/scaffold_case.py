#!/usr/bin/env python3
"""Initialize or resume an honest partial output while preserving the case contract."""
from __future__ import annotations

import argparse
import json
import platform
import subprocess
import sys
from pathlib import Path
from typing import Any

from common import (
    atomic_write_many, audit_storage_key, audit_value, case_identifier, contract_fields,
    json_text, jsonl_text, load_json, output_contract, placeholder_for_contract,
    set_audit_value, sha256_file, utc_now,
)

SUPPORTED_SUFFIXES = {".pdf", ".txt", ".md", ".json", ".csv", ".tsv"}


def tool_version(command: list[str]) -> str | None:
    try:
        completed = subprocess.run(command, capture_output=True, text=True, timeout=10, check=False)
        lines = (completed.stdout or completed.stderr).strip().splitlines()
        return lines[0] if lines else None
    except (OSError, subprocess.TimeoutExpired):
        return None


def collect_materials(case: Any, input_dir: Path, explicit: list[str]) -> tuple[list[Path], list[str]]:
    found: list[Path] = []
    missing: list[str] = []

    def add(path_value: str) -> None:
        if "://" in path_value:
            return
        candidate = Path(path_value)
        if not candidate.is_absolute():
            candidate = input_dir / candidate
        if candidate.suffix.lower() not in SUPPORTED_SUFFIXES:
            missing.append(f"Unsupported material type: {candidate}")
            return
        if candidate.is_file():
            found.append(candidate.resolve())
        else:
            missing.append(str(candidate))

    for item in explicit:
        add(item)

    def visit(value: Any, key: str = "") -> None:
        if isinstance(value, dict):
            for child_key, child in value.items():
                if child_key.lower() == "output_contract":
                    continue
                visit(child, child_key.lower())
        elif isinstance(value, list):
            for child in value:
                visit(child, key)
        elif isinstance(value, str) and any(token in key for token in ("path", "file", "material", "pdf", "paper", "attachment")):
            # A contract/schema label such as "paper": "string" is not a file path.
            if Path(value).suffix or "/" in value or "\\" in value:
                add(value)

    visit(case)
    if not found and not missing and input_dir.is_dir():
        found.extend(sorted(
            path.resolve() for path in input_dir.rglob("*")
            if path.is_file() and path.suffix.lower() in SUPPORTED_SUFFIXES
            and path.name not in {"case.json", "task.md"}
        ))
        if not found:
            missing.append(f"No supported source material found in {input_dir}")
    return list(dict.fromkeys(found)), list(dict.fromkeys(missing))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--task", default="/input/task.md")
    parser.add_argument("--input-dir", default="/input")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--material", action="append", default=[], help="Material path; may be repeated")
    parser.add_argument("--overwrite", action="store_true", help="Explicitly replace an existing result")
    args = parser.parse_args()

    case_path, task_path = Path(args.case), Path(args.task)
    output, work = Path(args.output), Path(args.work)
    case = load_json(case_path)
    if not isinstance(case, dict):
        parser.error("case.json must contain a JSON object")
    case_id = case_identifier(case)
    if not case_id:
        parser.error("No case_id/id found; do not invent one")
    contract = output_contract(case)
    fields = contract_fields(contract)
    result_path = output / "result.json"

    if result_path.exists() and not args.overwrite:
        existing = load_json(result_path)
        if not isinstance(existing, dict) or existing.get("case_id") != case_id:
            parser.error("Existing result belongs to another case or is invalid; inspect it before overwriting")
        print(json.dumps({
            "ok": True, "resumed": True, "case_id": case_id, "output": str(output),
            "contract_fields": fields,
            "status": audit_value(existing, "status", fields),
            "sources": audit_value(existing, "sources", fields),
        }, ensure_ascii=False, indent=2))
        return 0

    task_text = task_path.read_text(encoding="utf-8") if task_path.exists() else ""
    if not task_path.exists():
        print(f"WARNING: task file not found: {task_path}", file=sys.stderr)
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)

    materials, missing = collect_materials(case, Path(args.input_dir), args.material)
    sources = []
    for index, material in enumerate(materials, 1):
        sources.append({
            "source_id": f"S{index:03d}", "file_name": material.name, "path": str(material),
            "media_type": "application/pdf" if material.suffix.lower() == ".pdf" else "text/plain",
            "sha256": sha256_file(material), "role": "primary_material",
        })

    status = "blocked" if missing and not sources else "partial"
    reason = (
        "Required material is missing or unreadable; see uncertainty U0002."
        if status == "blocked" else
        "Initialized only; contract answers require source reading and verification."
    )
    uncertainties = [{
        "uncertainty_id": "U0001", "kind": "incomplete_reading",
        "statement": "The material has not yet been fully read and checked.",
        "affected_fields": fields, "status": "open",
    }]
    if missing:
        uncertainties.append({
            "uncertainty_id": "U0002", "kind": "missing_material",
            "statement": "Required material is missing, unsupported, or unavailable: " + ", ".join(missing),
            "affected_fields": fields, "status": "open",
        })
    changes = [{
        "timestamp": utc_now(), "actor": "skill", "action": "initialize_partial_output",
        "details": "Created contract-preserving scaffold; no scientific claims have been generated.",
    }]
    metadata = {
        "status": status, "status_reason": reason, "sources": sources,
        "uncertainties": uncertainties, "change_records": changes,
    }
    result: dict[str, Any] = {"case_id": case_id, audit_storage_key(fields): metadata}
    for key, value in metadata.items():
        set_audit_value(result, key, value, fields)
    if "result" not in fields:
        result["result"] = {
            "notes": "notes.jsonl", "readable_notes": "notes.md",
            "evidence": "evidence.jsonl", "section_map": "section_map.json",
        }
    for field in fields:
        if field != "case_id":
            result[field] = placeholder_for_contract(contract, field)
    section_map_value = {
        "case_id": case_id, "sections": [], "page_label_map": [], "reading_order_notes": [],
    }
    manifest_value = {
        "case_id": case_id, "started_at": utc_now(), "completed_at": None, "elapsed_seconds": None,
        "python": platform.python_version(), "platform": platform.platform(),
        "tools": {name: tool_version(command) for name, command in {
            "pdftotext": ["pdftotext", "-v"], "pdfinfo": ["pdfinfo", "-v"],
            "pdftoppm": ["pdftoppm", "-v"], "tesseract": ["tesseract", "--version"],
        }.items()},
        "input_case": str(case_path.resolve()), "input_case_sha256": sha256_file(case_path),
        "task_sha256": sha256_file(task_path) if task_path.exists() else None,
        "materials": sources, "missing_materials": missing, "commands": [],
        "limitations": ["OCR is optional and time-capped; unread pages remain explicit uncertainties."],
    }
    notes_markdown = (
        f"# 文献总结与结构化笔记\n\n- 案例标识：{case_id}\n- 当前状态：{status}\n\n"
        f"## 原始任务\n\n{task_text}\n\n## 阅读进展\n\n尚未完成正文阅读与证据核验。\n"
    )
    invalid_report = {"ok": False, "final_check": False, "validated_at": utc_now(),
                      "errors": ["Output changed; validation has not been rerun"], "warnings": []}
    atomic_write_many([
        (result_path, json_text(result)),
        (output / "notes.jsonl", jsonl_text([])),
        (output / "evidence.jsonl", jsonl_text([])),
        (output / "section_map.json", json_text(section_map_value)),
        (output / "run_manifest.json", json_text(manifest_value)),
        (output / "notes.md", notes_markdown),
        (output / "validation_report.json", json_text(invalid_report)),
    ])
    print(json.dumps({
        "ok": status != "blocked", "case_id": case_id, "output": str(output),
        "materials": [str(path) for path in materials], "missing_materials": missing,
        "contract_fields": fields, "status": status,
    }, ensure_ascii=False, indent=2))
    return 2 if status == "blocked" else 0


if __name__ == "__main__":
    raise SystemExit(main())

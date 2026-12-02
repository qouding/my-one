#!/usr/bin/env python3
"""Register one note and its evidence with verified anchors and rollback on write failure.

Input JSON contains the note fields plus an `evidence` array. Evidence accepts flat
source_id/physical_page/block_id/quote fields. `contract_fields` optionally maps this
note to original answer fields in result.field_notes.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from pathlib import Path
from typing import Any

from common import (
    atomic_write_many, audit_value, contract_fields, json_text, jsonl_text, load_json,
    normalize_text, output_contract, read_jsonl, set_audit_value, utc_now,
)

NOTE_TYPES = {"paper_card", "section_summary", "knowledge_point", "task_answer", "limitation",
              "negative_result", "method_condition", "translation", "verification"}
CLAIM_STATUSES = {"supported", "inferred", "uncertain", "not_reported", "conflicting"}


def next_id(records: list[dict[str, Any]], key: str, prefix: str) -> str:
    numbers = []
    for record in records:
        match = re.fullmatch(prefix + r"([0-9]+)", str(record.get(key, "")))
        if match:
            numbers.append(int(match.group(1)))
    return f"{prefix}{max(numbers, default=0) + 1:04d}"


def evidence_fingerprint(record: dict[str, Any]) -> tuple[Any, ...]:
    locator = record.get("locator", {})
    return (record.get("source_id"), locator.get("physical_page"), locator.get("block_id"),
            normalize_text(record.get("quote", "")))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument("--input", required=True, help="Note JSON file, or - for stdin")
    parser.add_argument("--extracted", action="append", required=True)
    args = parser.parse_args()
    output = Path(args.output)
    try:
        spec = json.load(sys.stdin) if args.input == "-" else load_json(args.input)
    except json.JSONDecodeError as error:
        parser.error(f"Invalid note JSON: {error}")
    if not isinstance(spec, dict):
        parser.error("Note input must be a JSON object")

    case = load_json(args.case)
    fields = contract_fields(output_contract(case))
    result = load_json(output / "result.json")
    notes = read_jsonl(output / "notes.jsonl")
    evidence_records = read_jsonl(output / "evidence.jsonl")
    blocks: dict[tuple[str, str], dict[str, Any]] = {}
    for directory in args.extracted:
        for block in read_jsonl(Path(directory) / "blocks.jsonl"):
            blocks[(str(block.get("source_id")), str(block.get("block_id")))] = block

    for key in ("type", "title", "content", "claim_status"):
        if key not in spec or spec[key] in (None, "", [], {}):
            parser.error(f"Missing note field: {key}")
    if spec["type"] not in NOTE_TYPES:
        parser.error(f"Invalid note type: {spec['type']}")
    if spec["claim_status"] not in CLAIM_STATUSES:
        parser.error(f"Invalid claim_status: {spec['claim_status']}")
    if spec["claim_status"] == "not_reported" and not spec.get("search_scope"):
        parser.error("not_reported requires search_scope")

    new_evidence = []
    for item in spec.get("evidence", []):
        if not isinstance(item, dict):
            parser.error("Every evidence entry must be an object")
        source_id = str(item.get("source_id", "S001"))
        block_id = str(item.get("block_id", ""))
        block = blocks.get((source_id, block_id))
        page = item.get("physical_page")
        quote = item.get("quote", "")
        visual = item.get("visual_verified") is True
        if not quote and not visual:
            parser.error("Text evidence requires quote; visual evidence requires visual_verified=true")
        if block_id and block is None:
            parser.error(f"Unknown source/block: {source_id} {block_id}")
        if block is not None:
            if page is None:
                page = block.get("page")
            if page != block.get("page"):
                parser.error(f"Evidence page {page} does not match block {block_id}")
        if quote:
            if block is None:
                parser.error("Text evidence requires a valid block_id")
            if normalize_text(quote) not in normalize_text(block.get("text", "")):
                parser.error(f"Quote does not match block {block_id}; copy it exactly or split cross-block text")
        elif not page:
            parser.error("Visual evidence requires physical_page")
        evidence_id = next_id(evidence_records + new_evidence, "evidence_id", "E")
        new_evidence.append({
            "evidence_id": evidence_id, "source_id": source_id,
            "locator": {
                "physical_page": page, "printed_page": item.get("printed_page"),
                "kind": item.get("kind", "paragraph"),
                "section_path": item.get("section_path", spec.get("section_path", [])),
                "block_id": block_id or None,
                "figure_table_equation_label": item.get("figure_table_equation_label"),
            },
            "quote": quote, "excerpt_context": item.get("excerpt_context", ""),
            "visual_verified": visual, "supports": item.get("supports", spec["title"]),
        })

    existing_ids = spec.get("evidence_ids", [])
    if not isinstance(existing_ids, list) or any(not isinstance(item, str) for item in existing_ids):
        parser.error("evidence_ids must be an array of strings")
    known = {item.get("evidence_id"): item for item in evidence_records}
    unknown = [item for item in existing_ids if item not in known]
    if unknown:
        parser.error(f"Unknown existing evidence IDs: {unknown}")
    linked_ids = list(dict.fromkeys(existing_ids + [item["evidence_id"] for item in new_evidence]))
    if spec["claim_status"] in {"supported", "inferred"} and not linked_ids:
        parser.error(f"{spec['claim_status']} note requires evidence")
    if spec["claim_status"] == "conflicting":
        all_linked = list(known.values()) + new_evidence
        by_id = {item.get("evidence_id"): item for item in all_linked}
        fingerprints = {evidence_fingerprint(by_id[item]) for item in linked_ids if item in by_id}
        if len(fingerprints) < 2:
            parser.error("conflicting note requires at least two distinct source locations or quotations")
    if spec["type"] == "knowledge_point" and not spec.get("canonical_key"):
        parser.error("knowledge_point requires canonical_key")

    note_id = next_id(notes, "note_id", "N")
    note = {key: value for key, value in spec.items() if key not in {"evidence", "contract_fields", "evidence_ids"}}
    note["note_id"] = note_id
    note["evidence_ids"] = linked_ids
    note.setdefault("section_path", [])
    if any(item["source_id"] and any(
        block.get("extraction_method") == "tesseract-ocr"
        for (source, block_id), block in blocks.items()
        if source == item["source_id"] and block_id == item["locator"]["block_id"]
    ) for item in new_evidence):
        note["human_review_required"] = True

    notes.append(note)
    evidence_records.extend(new_evidence)
    field_mapping = audit_value(result, "field_notes", fields)
    if not isinstance(field_mapping, dict):
        field_mapping = {}
    for field in spec.get("contract_fields", []):
        if field not in fields:
            parser.error(f"Unknown original contract field in mapping: {field}")
        field_mapping.setdefault(field, [])
        if note_id not in field_mapping[field]:
            field_mapping[field].append(note_id)
    set_audit_value(result, "field_notes", field_mapping, fields)
    changes = audit_value(result, "change_records", fields)
    if not isinstance(changes, list):
        changes = []
    changes.append({"timestamp": utc_now(), "actor": "agent", "action": "record_note",
                    "details": f"Added {note_id} with {len(new_evidence)} new evidence records."})
    set_audit_value(result, "change_records", changes, fields)

    invalid_report = {"ok": False, "final_check": False, "validated_at": utc_now(),
                      "errors": ["Notes changed; validation has not been rerun"], "warnings": []}
    atomic_write_many([
        (output / "notes.jsonl", jsonl_text(notes)),
        (output / "evidence.jsonl", jsonl_text(evidence_records)),
        (output / "result.json", json_text(result)),
        (output / "validation_report.json", json_text(invalid_report)),
    ])
    print(json.dumps({"ok": True, "note_id": note_id,
                      "evidence_ids": [item["evidence_id"] for item in new_evidence],
                      "contract_fields": spec.get("contract_fields", [])}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

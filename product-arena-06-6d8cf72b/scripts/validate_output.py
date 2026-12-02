#!/usr/bin/env python3
"""Validate the dynamic answer contract, provenance, notes, and source anchors.

--final checks that a deliverable is complete and safely saved for its declared status.
Use --require-success only when every answer must be complete and supported.
"""
from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any

from common import (
    audit_value, case_identifier, contract_definition, contract_fields, is_empty,
    iter_evidence_references, load_json, normalize_text, output_contract, read_jsonl,
    save_json, utc_now, validate_contract_value,
)

ALLOWED_STATUS = {"success", "partial", "unable_to_judge", "blocked"}
ALLOWED_CLAIM_STATUS = {"supported", "inferred", "uncertain", "not_reported", "conflicting"}
NOTE_TYPES = {"paper_card", "section_summary", "knowledge_point", "task_answer", "limitation",
              "negative_result", "method_condition", "translation", "verification"}


def evidence_fingerprint(record: dict[str, Any]) -> tuple[Any, ...]:
    locator = record.get("locator", {})
    return (record.get("source_id"), locator.get("physical_page"), locator.get("block_id"),
            normalize_text(record.get("quote", "")))


def validate(args: argparse.Namespace) -> dict[str, Any]:
    output = Path(args.output)
    errors: list[str] = []
    warnings: list[str] = []

    def read_json_checked(path: Path, default: Any) -> Any:
        if not path.exists():
            errors.append(f"Missing required file: {path.name}")
            return default
        try:
            return load_json(path)
        except (OSError, json.JSONDecodeError, UnicodeError) as error:
            errors.append(f"Invalid JSON in {path.name}: {error}")
            return default

    def read_jsonl_checked(path: Path) -> list[dict[str, Any]]:
        if not path.exists():
            errors.append(f"Missing required file: {path.name}")
            return []
        try:
            return read_jsonl(path)
        except (OSError, json.JSONDecodeError, UnicodeError, ValueError) as error:
            errors.append(f"Invalid JSONL in {path.name}: {error}")
            return []

    case = read_json_checked(Path(args.case), {})
    result = read_json_checked(output / "result.json", {})
    if not isinstance(result, dict):
        errors.append("result.json must contain a JSON object")
        result = {}
    section_map = read_json_checked(output / "section_map.json", {"sections": []})
    if not isinstance(section_map, dict):
        errors.append("section_map.json must contain a JSON object")
        section_map = {"sections": []}
    notes = read_jsonl_checked(output / "notes.jsonl")
    evidence = read_jsonl_checked(output / "evidence.jsonl")
    notes_md_path = output / "notes.md"
    if not notes_md_path.exists():
        errors.append("Missing required file: notes.md")
    manifest = read_json_checked(output / "run_manifest.json", {})

    contract = output_contract(case) if isinstance(case, dict) else None
    fields = contract_fields(contract)
    expected_case_id = case_identifier(case) if isinstance(case, dict) else ""
    actual_case_id = result.get("case_id")
    if expected_case_id and actual_case_id != expected_case_id:
        errors.append(f"case_id mismatch: expected {expected_case_id!r}, found {actual_case_id!r}")
    if not actual_case_id:
        errors.append("result.json lacks case_id")

    status = audit_value(result, "status", fields)
    reason = audit_value(result, "status_reason", fields)
    sources = audit_value(result, "sources", fields)
    uncertainties = audit_value(result, "uncertainties", fields)
    changes = audit_value(result, "change_records", fields)
    field_notes = audit_value(result, "field_notes", fields)
    if status not in ALLOWED_STATUS:
        errors.append(f"status must be one of {sorted(ALLOWED_STATUS)}; found {status!r}")
    if args.require_success and status != "success":
        errors.append(f"--require-success found status={status!r}")
    if status in {"partial", "unable_to_judge", "blocked"}:
        if is_empty(reason):
            errors.append("Non-success status requires an explicit status_reason")
        if not isinstance(uncertainties, list) or not uncertainties:
            errors.append("Non-success status requires at least one uncertainty/limitation record")
    for name, value in (("sources", sources), ("uncertainties", uncertainties), ("change_records", changes)):
        if not isinstance(value, list):
            errors.append(f"result audit field {name} must be an array")
    if not isinstance(changes, list) or not changes:
        errors.append("change_records must contain at least the initialization/finalization record")
    else:
        for index, change in enumerate(changes):
            if not isinstance(change, dict) or any(not isinstance(change.get(key), str) or not change.get(key)
                                                   for key in ("timestamp", "actor", "action", "details")):
                errors.append(f"change_records[{index}] requires nonempty timestamp/actor/action/details")
    if "result" not in fields and "result" not in result:
        errors.append("Missing result file index (result)")
    if isinstance(manifest, dict) and manifest.get("case_id") not in (None, actual_case_id):
        errors.append("run_manifest.case_id does not match result.case_id")
    if args.final:
        if not isinstance(manifest, dict) or not manifest.get("completed_at"):
            errors.append("Final output requires run_manifest.completed_at; use finalize_case.py")
        if not isinstance(manifest, dict) or not isinstance(manifest.get("elapsed_seconds"), (int, float)):
            errors.append("Final output requires measured run_manifest.elapsed_seconds")

    for field in fields:
        if field not in result:
            errors.append(f"Missing original output_contract field: {field}")
            continue
        value = result[field]
        definition = contract_definition(contract, field)
        errors.extend(validate_contract_value(value, definition, field, allow_placeholder=status != "success", root=contract))
        if status == "success" and field != "case_id":
            # Null is valid only when the original contract explicitly allows it.
            if (isinstance(value, str) and not value.strip()) or value == {}:
                errors.append(f"Successful answer field is empty: {field}")
            # Every nonempty answer field must link to a note or carry its own evidence IDs.
            has_direct_evidence = any(isinstance(refs, list) and bool(refs)
                                      for _, refs in iter_evidence_references(value, field))
            mapped = isinstance(field_notes, dict) and bool(field_notes.get(field))
            if not mapped and not has_direct_evidence:
                errors.append(f"Answer field {field} lacks field_notes or nested evidence_ids linkage")

    pages_by_source: dict[str, dict[int, str]] = {}
    blocks_by_source: dict[str, dict[str, dict[str, Any]]] = {}
    source_hashes: dict[str, str] = {}
    extraction_unresolved_pages: set[tuple[str, int]] = set()
    for directory_text in args.extracted:
        directory = Path(directory_text)
        document = read_json_checked(directory / "document.json", {})
        source_id = document.get("source_id") if isinstance(document, dict) else None
        if not source_id:
            errors.append(f"Extraction metadata lacks source_id: {directory / 'document.json'}")
            continue
        page_records = read_jsonl_checked(directory / "pages.jsonl")
        block_records = read_jsonl_checked(directory / "blocks.jsonl")
        pages_by_source[source_id] = {
            int(record["physical_page"]): record.get("text", "")
            for record in page_records if isinstance(record.get("physical_page"), int)
        }
        blocks_by_source[source_id] = {
            str(record["block_id"]): record for record in block_records if record.get("block_id")
        }
        source_hashes[source_id] = document.get("sha256", "")
        for unresolved in document.get("unresolved_low_text_pages", []):
            warnings.append(f"{source_id} physical page {unresolved} has insufficient extracted text")
            if isinstance(unresolved, int):
                extraction_unresolved_pages.add((source_id, unresolved))
        for unprocessed in document.get("ocr_pages_not_processed", []):
            if isinstance(unprocessed, int):
                extraction_unresolved_pages.add((source_id, unprocessed))
        for warning in document.get("warnings", []):
            warnings.append(f"{source_id} extraction: {warning}")

    declared_sources = sources if isinstance(sources, list) else []
    declared_source_ids = {source.get("source_id") for source in declared_sources if isinstance(source, dict)}
    if status == "success" and not declared_source_ids:
        errors.append("Successful output must identify at least one source")
    if declared_source_ids and not args.extracted:
        errors.append("Declared sources require at least one --extracted directory")

    evidence_by_id: dict[str, dict[str, Any]] = {}
    valid_evidence_ids: set[str] = set()
    ocr_evidence_ids: set[str] = set()
    visual_evidence_count = 0
    for record in evidence:
        evidence_id = record.get("evidence_id")
        line = record.get("_line", "?")
        if not isinstance(evidence_id, str) or not re.fullmatch(r"E[0-9]{4,}", evidence_id):
            errors.append(f"evidence.jsonl line {line}: evidence_id must match E0001 format")
            continue
        if evidence_id in evidence_by_id:
            errors.append(f"Duplicate evidence_id: {evidence_id}")
            continue
        evidence_by_id[evidence_id] = record
        source_id = record.get("source_id")
        locator = record.get("locator")
        if source_id not in declared_source_ids:
            errors.append(f"{evidence_id}: source_id {source_id!r} is not declared in result sources")
            continue
        if not isinstance(locator, dict):
            errors.append(f"{evidence_id}: locator must be an object")
            continue
        page = locator.get("physical_page", locator.get("page"))
        if source_id not in pages_by_source:
            errors.append(f"{evidence_id}: source_id {source_id!r} has no extraction")
            continue
        if not isinstance(page, int) or page not in pages_by_source[source_id]:
            errors.append(f"{evidence_id}: invalid physical page {page!r} for {source_id}")
            continue
        kind = locator.get("kind")
        if kind not in {"paragraph", "heading", "figure", "table", "equation", "data_field", "appendix", "page", "image"}:
            errors.append(f"{evidence_id}: invalid locator.kind {kind!r}")
        quote = record.get("quote", "")
        if not isinstance(quote, str):
            errors.append(f"{evidence_id}: quote must be a string")
            continue
        block_id = locator.get("block_id")
        block = None
        if block_id:
            block = blocks_by_source.get(source_id, {}).get(str(block_id))
            if block is None:
                errors.append(f"{evidence_id}: unknown block_id {block_id!r}")
                continue
            if block.get("page") != page:
                errors.append(f"{evidence_id}: block {block_id} does not belong to page {page}")
                continue
            if block.get("extraction_method") == "tesseract-ocr":
                ocr_evidence_ids.add(evidence_id)
        visual_only = record.get("visual_verified") is True and not quote.strip()
        if visual_only:
            if kind not in {"figure", "table", "equation", "image"}:
                errors.append(f"{evidence_id}: quote-free visual evidence must locate a figure/table/equation/image")
                continue
            visual_evidence_count += 1
            warnings.append(f"{evidence_id}: visual evidence requires human inspection")
            valid_evidence_ids.add(evidence_id)
            continue
        if not quote.strip():
            errors.append(f"{evidence_id}: empty quote requires visual_verified=true for visual material")
            continue
        page_text = pages_by_source[source_id][page]
        if quote not in page_text and normalize_text(quote) not in normalize_text(page_text):
            errors.append(f"{evidence_id}: quotation does not match {source_id} physical page {page}")
            continue
        if block is not None and normalize_text(quote) not in normalize_text(block.get("text", "")):
            errors.append(f"{evidence_id}: quotation does not match cited block {block_id}; split cross-block evidence")
            continue
        if not block_id and kind in {"paragraph", "heading", "data_field"}:
            warnings.append(f"{evidence_id}: no block_id; only a page-level textual anchor")
        if not record.get("excerpt_context"):
            warnings.append(f"{evidence_id}: no excerpt_context")
        valid_evidence_ids.add(evidence_id)

    note_ids: set[str] = set()
    canonical_keys: dict[tuple[str, tuple[str, ...]], str] = {}
    supported_notes = anchored_notes = unresolved_notes = 0
    referenced_evidence: set[str] = set()
    for note in notes:
        note_id = note.get("note_id")
        line = note.get("_line", "?")
        if not isinstance(note_id, str) or not re.fullmatch(r"N[0-9]{4,}", note_id):
            errors.append(f"notes.jsonl line {line}: note_id must match N0001 format")
            continue
        if note_id in note_ids:
            errors.append(f"Duplicate note_id: {note_id}")
        note_ids.add(note_id)
        if note.get("type") not in NOTE_TYPES:
            errors.append(f"{note_id}: invalid type {note.get('type')!r}")
        for field in ("title", "content", "claim_status"):
            if is_empty(note.get(field)):
                errors.append(f"{note_id}: missing or empty {field}")
        if not isinstance(note.get("title"), str) or not isinstance(note.get("content"), (str, dict)):
            errors.append(f"{note_id}: title must be string and content must be string/object")
        claim_status = note.get("claim_status")
        if claim_status not in ALLOWED_CLAIM_STATUS:
            errors.append(f"{note_id}: invalid claim_status {claim_status!r}")
        if not isinstance(note.get("section_path"), list) or any(not isinstance(item, str) for item in note.get("section_path", [])):
            errors.append(f"{note_id}: section_path must be an array of strings")
        evidence_ids = note.get("evidence_ids")
        if not isinstance(evidence_ids, list) or any(not isinstance(item, str) for item in evidence_ids):
            errors.append(f"{note_id}: evidence_ids must be an array of strings")
            evidence_ids = []
        if len(set(evidence_ids)) != len(evidence_ids):
            errors.append(f"{note_id}: evidence_ids must be unique")
        referenced_evidence.update(evidence_ids)
        for evidence_id in evidence_ids:
            if evidence_id not in evidence_by_id:
                errors.append(f"{note_id}: unknown evidence_id {evidence_id!r}")
            elif evidence_id not in valid_evidence_ids:
                errors.append(f"{note_id}: evidence {evidence_id} failed source validation")
        if claim_status in {"supported", "inferred", "conflicting"}:
            supported_notes += 1
            if evidence_ids:
                anchored_notes += 1
            else:
                errors.append(f"{note_id}: {claim_status} requires evidence")
        if claim_status == "conflicting":
            fingerprints = {evidence_fingerprint(evidence_by_id[item]) for item in evidence_ids
                            if item in evidence_by_id and item in valid_evidence_ids}
            if len(fingerprints) < 2:
                errors.append(f"{note_id}: conflicting requires at least two distinct source locations or quotations")
        if claim_status in {"uncertain", "not_reported"}:
            unresolved_notes += 1
        if claim_status == "not_reported" and not note.get("search_scope"):
            errors.append(f"{note_id}: not_reported requires search_scope")
        if any(item in ocr_evidence_ids for item in evidence_ids) and note.get("human_review_required") is not True:
            errors.append(f"{note_id}: OCR-linked notes require human_review_required=true")
        if note.get("type") == "knowledge_point":
            canonical_key = note.get("canonical_key")
            if not canonical_key:
                errors.append(f"{note_id}: knowledge_point requires canonical_key")
            else:
                source_scope = tuple(sorted({str(evidence_by_id[item].get("source_id"))
                                             for item in evidence_ids if item in evidence_by_id}))
                scoped = (str(canonical_key), source_scope)
                if scoped in canonical_keys:
                    errors.append(f"{note_id}: duplicate canonical_key in the same source scope with {canonical_keys[scoped]}")
                else:
                    canonical_keys[scoped] = note_id
        if note.get("type") == "section_summary" and not note.get("section_path"):
            errors.append(f"{note_id}: section_summary requires section_path")

    for evidence_id in sorted(set(evidence_by_id) - referenced_evidence):
        warnings.append(f"Orphan evidence record: {evidence_id}")

    if section_map.get("case_id") != actual_case_id:
        errors.append("section_map.case_id does not match result.case_id")
    sections = section_map.get("sections", [])
    if not isinstance(sections, list):
        errors.append("section_map.sections must be an array")
        sections = []
    section_ids: set[str] = set()
    for section in sections:
        if not isinstance(section, dict):
            errors.append("Every section_map entry must be an object")
            continue
        section_id = section.get("section_id")
        if not section_id:
            errors.append("Every section_map entry requires section_id")
            continue
        if section_id in section_ids:
            errors.append(f"Duplicate section_id: {section_id}")
        section_ids.add(section_id)
        for field in ("title", "section_path", "start_physical_page", "end_physical_page", "source_block_id"):
            if is_empty(section.get(field)):
                warnings.append(f"{section_id}: section_map field {field} is empty")
        if not isinstance(section.get("section_path"), list) or any(not isinstance(item, str) for item in section.get("section_path", [])):
            errors.append(f"{section_id}: section_path must be an array of strings")
        start, end = section.get("start_physical_page"), section.get("end_physical_page")
        valid_range = (isinstance(start, int) and not isinstance(start, bool) and
                       isinstance(end, int) and not isinstance(end, bool) and 1 <= start <= end)
        if not valid_range:
            errors.append(f"{section_id}: invalid physical page range {start!r}..{end!r}")
        block_id = section.get("source_block_id")
        matches = [(source_id, blocks_by_source[source_id][str(block_id)]) for source_id in blocks_by_source
                   if block_id and str(block_id) in blocks_by_source[source_id]]
        if len(matches) != 1:
            errors.append(f"{section_id}: source_block_id {block_id!r} does not resolve to exactly one extracted block")
        elif valid_range:
            source_id, block = matches[0]
            if block.get("page") != start:
                errors.append(f"{section_id}: source block is not on start_physical_page")
            if start not in pages_by_source.get(source_id, {}) or end not in pages_by_source.get(source_id, {}):
                errors.append(f"{section_id}: page range is outside extracted source {source_id}")
        summary_ids = section.get("summary_note_ids", [])
        if not isinstance(summary_ids, list):
            errors.append(f"{section_id}: summary_note_ids must be an array")
        else:
            for note_id in summary_ids:
                if note_id not in note_ids:
                    errors.append(f"{section_id}: unknown summary_note_id {note_id!r}")
    if status == "success" and not notes:
        errors.append("Successful output cannot have empty notes.jsonl")
    if status == "success" and not sections:
        warnings.append("Successful output has no section map; verify whether the source lacks sections")

    seen_source_ids: set[str] = set()
    for source in declared_sources:
        if not isinstance(source, dict):
            errors.append("Every result source must be an object")
            continue
        source_id = source.get("source_id")
        if not source_id:
            errors.append("Every result source requires source_id")
            continue
        if not source.get("file_name"):
            errors.append(f"{source_id}: source file_name is required")
        if not re.fullmatch(r"[0-9a-f]{64}", str(source.get("sha256", ""))):
            errors.append(f"{source_id}: source sha256 must be 64 lowercase hex characters")
        if source_id in seen_source_ids:
            errors.append(f"Duplicate source_id: {source_id}")
        seen_source_ids.add(source_id)
        if source_id not in pages_by_source:
            errors.append(f"Declared source {source_id} has no extraction")
        elif source.get("sha256") != source_hashes[source_id]:
            errors.append(f"Source SHA-256 mismatch for {source_id}")

    uncertainty_records = uncertainties if isinstance(uncertainties, list) else []
    uncertainty_ids: set[str] = set()
    for item in uncertainty_records:
        if not isinstance(item, dict) or not item.get("uncertainty_id"):
            errors.append("Every uncertainty requires a nonempty uncertainty_id")
            continue
        uncertainty_id = item["uncertainty_id"]
        if not item.get("kind") or not isinstance(item.get("statement"), str) or not item.get("statement"):
            errors.append(f"{uncertainty_id}: kind and nonempty statement are required")
        if item.get("status") not in {"open", "resolved", "human_review_required"}:
            errors.append(f"{uncertainty_id}: invalid uncertainty status {item.get('status')!r}")
        if uncertainty_id in uncertainty_ids:
            errors.append(f"Duplicate uncertainty_id: {uncertainty_id}")
        uncertainty_ids.add(uncertainty_id)
        if status == "success" and item.get("status") == "open" and item.get("kind") in {"incomplete_reading", "missing_material"}:
            errors.append(f"Success contradicts open uncertainty {uncertainty_id} ({item.get('kind')})")
    visual_pages = set()
    for evidence_id in valid_evidence_ids:
        item = evidence_by_id[evidence_id]
        if item.get("visual_verified") is True:
            visual_pages.add((item.get("source_id"), item.get("locator", {}).get("physical_page")))
    documented_pages = set()
    for item in uncertainty_records:
        if not isinstance(item, dict):
            continue
        for affected in item.get("affected_pages", []):
            if isinstance(affected, dict) and isinstance(affected.get("physical_page"), int):
                documented_pages.add((affected.get("source_id"), affected.get("physical_page")))
    if status == "success":
        for source_id, page in sorted(extraction_unresolved_pages):
            if (source_id, page) not in visual_pages | documented_pages:
                errors.append(f"Success requires visual evidence or an explicit affected_pages uncertainty for unread {source_id} page {page}")
    for note in notes:
        note_uncertainties = note.get("uncertainty_ids", [])
        if not isinstance(note_uncertainties, list):
            errors.append(f"{note.get('note_id')}: uncertainty_ids must be an array")
            continue
        for uncertainty_id in note_uncertainties:
            if uncertainty_id not in uncertainty_ids:
                errors.append(f"{note.get('note_id')}: unknown uncertainty_id {uncertainty_id!r}")

    for path, reference_list in iter_evidence_references(result):
        if not isinstance(reference_list, list):
            errors.append(f"{path} must be an array")
            continue
        for evidence_id in reference_list:
            if evidence_id not in valid_evidence_ids:
                errors.append(f"{path} references missing or invalid evidence {evidence_id!r}")
    if isinstance(field_notes, dict):
        for field, note_list in field_notes.items():
            if field not in fields:
                errors.append(f"field_notes references undeclared contract field {field!r}")
            if not isinstance(note_list, list):
                errors.append(f"field_notes.{field} must be an array")
                continue
            for note_id in note_list:
                if note_id not in note_ids:
                    errors.append(f"field_notes.{field} references unknown note {note_id!r}")
    elif field_notes is not None:
        errors.append("field_notes must be an object")

    if notes_md_path.exists() and not errors:
        try:
            from render_notes import build_markdown
            expected_markdown = build_markdown(result, notes, evidence)
            if notes_md_path.read_text(encoding="utf-8") != expected_markdown:
                errors.append("notes.md is stale; rerun render_notes.py or finalize_case.py")
        except (OSError, UnicodeError) as error:
            errors.append(f"Could not verify notes.md freshness: {error}")

    metrics = {
        "contract_field_count": len(fields),
        "contract_field_nonempty_count": sum(field in result and not is_empty(result[field]) for field in fields),
        "note_count": len(notes), "evidence_count": len(evidence),
        "valid_evidence_count": len(valid_evidence_ids),
        "valid_evidence_rate": round(len(valid_evidence_ids) / len(evidence), 6) if evidence else None,
        "evidence_bearing_note_count": supported_notes,
        "anchored_evidence_bearing_note_count": anchored_notes,
        "anchored_note_rate": round(anchored_notes / supported_notes, 6) if supported_notes else None,
        "unresolved_note_count": unresolved_notes,
        "visual_evidence_count_requiring_human_check": visual_evidence_count,
        "section_count": len(sections),
        "note_types": dict(Counter(str(note.get("type")) for note in notes)),
        "claim_statuses": dict(Counter(str(note.get("claim_status")) for note in notes)),
    }
    return {
        "case_id": actual_case_id, "validated_at": utc_now(), "final_check": args.final,
        "require_success": args.require_success, "ok": not errors, "errors": errors, "warnings": warnings,
        "metrics": metrics,
        "machine_checks": [
            "all original output_contract fields, declared types, nested required properties, enums, and array items",
            "answer-field linkage through field_notes or nested evidence_ids",
            "run status, limitations, sources, change records, and measured finalization metadata",
            "JSONL schemas, unique IDs, conflict evidence, OCR review, and source-scoped knowledge-point deduplication",
            "verbatim/normalized quotation match on the cited physical page and coordinate block",
            "source SHA-256 consistency, declared-source membership, and explicit not_reported search scope",
            "notes.md deterministic freshness",
        ],
        "human_checks_required": [
            "Confirm section headings and reading order against rendered pages, especially multi-column layouts.",
            "Inspect figure/table/equation evidence visually; text extraction cannot verify graphical content.",
            "Check conditions, negative results, limitations, and source claim strength.",
            "Confirm that answers address task.md rather than only completing a generic template.",
        ],
        "interpretation": "Machine-valid structure and anchors do not prove semantic correctness or completeness.",
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--case", default="/input/case.json")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument("--extracted", action="append", default=[])
    parser.add_argument("--final", action="store_true", help="Require final provenance and a fresh readable artifact")
    parser.add_argument("--require-success", action="store_true", help="Additionally require complete supported answers")
    args = parser.parse_args()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    try:
        report = validate(args)
        code = 1 if report["errors"] else 0
    except Exception as error:  # Always replace stale reports with an honest failure.
        report = {"case_id": None, "validated_at": utc_now(), "final_check": args.final,
                  "require_success": args.require_success, "ok": False,
                  "errors": [f"Validator internal error: {type(error).__name__}: {error}"], "warnings": [],
                  "metrics": {}, "human_checks_required": ["Inspect validator failure before submission."]}
        code = 2
    save_json(output / "validation_report.json", report)
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return code


if __name__ == "__main__":
    raise SystemExit(main())

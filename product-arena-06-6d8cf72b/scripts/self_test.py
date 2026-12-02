#!/usr/bin/env python3
"""Dependency-free synthetic regression tests; never uses benchmark cases or answers."""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from common import contract_fields, output_contract, validate_contract_value

SCRIPT_DIR = Path(__file__).resolve().parent
ENV = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}


def check(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


def invoke(command: list[str], expected: int = 0) -> subprocess.CompletedProcess[str]:
    completed = subprocess.run(command, capture_output=True, text=True, env=ENV, check=False, timeout=60)
    if completed.returncode != expected:
        raise AssertionError(f"Expected exit {expected}, got {completed.returncode}: {command}\n{completed.stdout}\n{completed.stderr}")
    return completed


def dump(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def main() -> int:
    variants = [
        ({"fields": {"title": {"type": "string"}, "type": {"type": "string"}}}, ["title", "type"]),
        ({"properties": {"answer": {"type": "object"}}}, ["answer"]),
        ([{"name": "answer", "type": "string"}, {"name": "items", "type": "array"}], ["answer", "items"]),
        ({"title": {"type": "string"}, "description": {"type": "string"}}, ["title", "description"]),
        ({"fields": {"type": "string"}}, ["type"]),
        ({"$schema": "https://json-schema.org/draft/2020-12/schema", "$ref": "#/$defs/Root",
          "$defs": {"Root": {"type": "object", "properties": {"answer": {"type": "string"}}}}}, ["answer"]),
    ]
    for contract, expected in variants:
        check(contract_fields(contract) == expected, f"Contract fields mismatch: {contract}")
    check(output_contract({"case": {"output_contract": {"fields": ["x"]}}}) == {"fields": ["x"]}, "Nested contract")
    check(contract_fields({"properties": {"type": "string"}, "title": {"type": "string"}}) == ["properties", "title"],
          "Direct mapping with a properties field")
    check(contract_fields({"type": "object", "title": "string"}) == ["type", "title"], "Shorthand type/title mapping")
    ref_contract = {"$defs": {"Text": {"type": "string"}}, "type": "object",
                    "properties": {"answer": {"$ref": "#/$defs/Text"}}}
    check(validate_contract_value(42, {"$ref": "#/$defs/Text"}, "answer", allow_placeholder=False, root=ref_contract),
          "Property-level $ref must enforce its target type")

    with tempfile.TemporaryDirectory(prefix="literature-skill-selftest-") as temporary:
        root = Path(temporary)
        input_dir, output, extracted = root / "input", root / "output", root / "extracted" / "S001"
        input_dir.mkdir(parents=True)
        material = input_dir / "paper.md"
        material.write_text(
            "1 Introduction\n\nWe ask whether a synthetic marker identifies group membership.\n\n"
            "3 Results\n\nThe marker was present in 6 of 12 records.\n\nNo causal test was performed.\n",
            encoding="utf-8",
        )
        case_path = input_dir / "case.json"
        task_path = input_dir / "task.md"
        dump(case_path, {"case_id": "selftest-001", "materials": [{"path": "paper.md"}],
                         "output_contract": {"fields": {
                             "research_question": {"type": "string"},
                             "main_findings": {"type": "array", "items": {"type": "string"}, "minItems": 1},
                             "limitations": {"type": "string"}}}})
        task_path.write_text("Extract question, findings, and limitations with evidence.", encoding="utf-8")
        invoke([sys.executable, str(SCRIPT_DIR / "scaffold_case.py"), "--case", str(case_path),
                "--task", str(task_path), "--input-dir", str(input_dir), "--output", str(output), "--work", str(root)])
        invoke([sys.executable, str(SCRIPT_DIR / "extract_text.py"), str(material),
                "--doc-id", "S001", "--output", str(extracted)])

        notes = [
            {"type": "task_answer", "title": "Question and finding", "claim_status": "supported",
             "content": {"question": "Synthetic group identification", "finding": "6 of 12"},
             "section_path": ["1 Introduction", "3 Results"], "contract_fields": ["research_question", "main_findings"],
             "evidence": [
                 {"source_id": "S001", "block_id": "S001:p0001:b0002",
                  "quote": "We ask whether a synthetic marker identifies group membership.", "kind": "paragraph"},
                 {"source_id": "S001", "block_id": "S001:p0001:b0004",
                  "quote": "The marker was present in 6 of 12 records.", "kind": "paragraph"}]},
            {"type": "limitation", "title": "No causal test", "claim_status": "supported",
             "content": "No causal test was performed.", "section_path": ["3 Results"],
             "contract_fields": ["limitations"], "evidence": [
                 {"source_id": "S001", "block_id": "S001:p0001:b0005",
                  "quote": "No causal test was performed.", "kind": "paragraph"}]},
        ]
        for index, note in enumerate(notes, 1):
            path = root / f"note{index}.json"
            dump(path, note)
            invoke([sys.executable, str(SCRIPT_DIR / "record_note.py"), "--case", str(case_path),
                    "--output", str(output), "--input", str(path), "--extracted", str(extracted)])
        dump(output / "section_map.json", {"case_id": "selftest-001", "sections": [
            {"section_id": "SEC01", "title": "1 Introduction", "section_path": ["1 Introduction"],
             "start_physical_page": 1, "end_physical_page": 1, "source_block_id": "S001:p0001:b0001",
             "summary_note_ids": ["N0001"]},
            {"section_id": "SEC02", "title": "3 Results", "section_path": ["3 Results"],
             "start_physical_page": 1, "end_physical_page": 1, "source_block_id": "S001:p0001:b0003",
             "summary_note_ids": ["N0001", "N0002"]}], "page_label_map": [], "reading_order_notes": []})
        answers = root / "answers.json"
        dump(answers, {"research_question": "Synthetic group identification",
                       "main_findings": ["Marker present in 6 of 12 records."],
                       "limitations": "No causal test was performed."})
        invoke([sys.executable, str(SCRIPT_DIR / "finalize_case.py"), "--case", str(case_path),
                "--output", str(output), "--answers", str(answers), "--status", "success",
                "--extracted", str(extracted)])
        report = json.loads((output / "validation_report.json").read_text(encoding="utf-8"))
        check(report["ok"] and report["metrics"]["valid_evidence_count"] == 3, "Successful final validation")

        # Failed and non-final runs are not accepted as valid comparison baselines.
        baseline = root / "baseline"
        shutil.copytree(output, baseline)
        comparison = root / "comparison.json"
        invoke([sys.executable, str(SCRIPT_DIR / "compare_outputs.py"), "--baseline", str(baseline),
                "--enhanced", str(output), "--destination", str(comparison)])
        bad_baseline = json.loads((baseline / "validation_report.json").read_text(encoding="utf-8"))
        bad_baseline["final_check"] = False
        dump(baseline / "validation_report.json", bad_baseline)
        invoke([sys.executable, str(SCRIPT_DIR / "compare_outputs.py"), "--baseline", str(baseline),
                "--enhanced", str(output), "--destination", str(comparison)], expected=2)

        # Malformed nullable fields produce a validation error, not an exception or stale pass.
        note_rows = [json.loads(line) for line in (output / "notes.jsonl").read_text(encoding="utf-8").splitlines()]
        note_rows[0]["evidence_ids"] = None
        (output / "notes.jsonl").write_text("".join(json.dumps(row) + "\n" for row in note_rows), encoding="utf-8")
        invoke([sys.executable, str(SCRIPT_DIR / "validate_output.py"), "--case", str(case_path),
                "--output", str(output), "--extracted", str(extracted), "--final"], expected=1)
        report = json.loads((output / "validation_report.json").read_text(encoding="utf-8"))
        check(any("evidence_ids must be an array" in error for error in report["errors"]), "Malformed note rejection")

        # Missing material remains a structurally valid, honest blocked deliverable.
        blocked_in, blocked_out = root / "blocked-input", root / "blocked-output"
        blocked_in.mkdir()
        blocked_case = blocked_in / "case.json"
        dump(blocked_case, {"case_id": "blocked-001", "materials": [{"path": "absent.pdf"}],
                            "output_contract": {"fields": {"title": {"type": "string"}}}})
        (blocked_in / "task.md").write_text("Read the absent material.", encoding="utf-8")
        invoke([sys.executable, str(SCRIPT_DIR / "scaffold_case.py"), "--case", str(blocked_case),
                "--task", str(blocked_in / "task.md"), "--input-dir", str(blocked_in),
                "--output", str(blocked_out), "--work", str(root)], expected=2)
        invoke([sys.executable, str(SCRIPT_DIR / "finalize_case.py"), "--case", str(blocked_case),
                "--output", str(blocked_out), "--status", "blocked"])
        check(json.loads((blocked_out / "validation_report.json").read_text(encoding="utf-8"))["ok"], "Blocked final output")

        # Reserved names belong to the contract; audit state remains in run_metadata.
        reserved_case = root / "reserved.json"
        dump(reserved_case, {"case_id": "reserved-001", "output_contract": {"fields": {
            "case_id": {"type": "string"}, "status": {"type": "string"}, "title": {"type": "string"}}}})
        reserved_out = root / "reserved-output"
        invoke([sys.executable, str(SCRIPT_DIR / "scaffold_case.py"), "--case", str(reserved_case),
                "--task", str(task_path), "--input-dir", str(input_dir), "--output", str(reserved_out), "--work", str(root)])
        reserved = json.loads((reserved_out / "result.json").read_text(encoding="utf-8"))
        check(reserved["case_id"] == "reserved-001" and reserved["status"] is None, "Reserved fields")
        check(reserved["run_metadata"]["status"] == "partial", "Audit status")
        resumed = invoke([sys.executable, str(SCRIPT_DIR / "scaffold_case.py"), "--case", str(reserved_case),
                          "--task", str(task_path), "--input-dir", str(input_dir), "--output", str(reserved_out), "--work", str(root)])
        check(json.loads(resumed.stdout)["resumed"], "Non-destructive resume")

        # A contract field named run_metadata uses a separate audit sidecar key.
        audit_collision = root / "audit-collision.json"
        dump(audit_collision, {"case_id": "audit-collision", "materials": [{"path": "paper.md"}],
                               "output_contract": {"fields": {"run_metadata": {"type": "object"},
                                                              "status": {"type": "string"}}}})
        collision_out = root / "collision-output"
        invoke([sys.executable, str(SCRIPT_DIR / "scaffold_case.py"), "--case", str(audit_collision),
                "--task", str(task_path), "--input-dir", str(input_dir), "--output", str(collision_out), "--work", str(root)])
        collision = json.loads((collision_out / "result.json").read_text(encoding="utf-8"))
        check(collision["run_metadata"] == {} and collision["_literature_audit"]["status"] == "partial",
              "run_metadata contract collision")
        metadata_case = root / "metadata-case.json"
        dump(metadata_case, {"case_id": "metadata-case", "output_contract": {"fields": {"paper": "string"}}})
        metadata_out = root / "metadata-output"
        invoke([sys.executable, str(SCRIPT_DIR / "scaffold_case.py"), "--case", str(metadata_case),
                "--task", str(task_path), "--input-dir", str(input_dir), "--output", str(metadata_out), "--work", str(root)])
        metadata_result = json.loads((metadata_out / "result.json").read_text(encoding="utf-8"))
        check(metadata_result["status"] == "partial" and metadata_result["sources"][0]["file_name"] == "paper.md",
              "Contract metadata is not a material path")

        # Wrong empty-container types are rejected even for blocked/partial outputs.
        wrong_case = root / "wrong-type.json"
        dump(wrong_case, {"case_id": "wrong-type", "materials": [{"path": "paper.md"}],
                          "output_contract": {"fields": {"answer": {"type": "string"}}}})
        wrong_out = root / "wrong-output"
        invoke([sys.executable, str(SCRIPT_DIR / "scaffold_case.py"), "--case", str(wrong_case),
                "--task", str(task_path), "--input-dir", str(input_dir), "--output", str(wrong_out), "--work", str(root)])
        wrong_answers = root / "wrong-answers.json"
        dump(wrong_answers, {"answer": []})
        invoke([sys.executable, str(SCRIPT_DIR / "finalize_case.py"), "--case", str(wrong_case),
                "--output", str(wrong_out), "--answers", str(wrong_answers), "--status", "blocked",
                "--extracted", str(extracted)], expected=1)

        # Explicitly nullable answers may be null when linked to a scoped not_reported note.
        nullable_case = root / "nullable.json"
        dump(nullable_case, {"case_id": "nullable", "materials": [{"path": "paper.md"}],
                             "output_contract": {"fields": {"answer": {"type": ["string", "null"]}}}})
        nullable_out = root / "nullable-output"
        invoke([sys.executable, str(SCRIPT_DIR / "scaffold_case.py"), "--case", str(nullable_case),
                "--task", str(task_path), "--input-dir", str(input_dir), "--output", str(nullable_out), "--work", str(root)])
        nullable_note = root / "nullable-note.json"
        dump(nullable_note, {"type": "task_answer", "title": "Answer not reported", "content": "Not reported",
                             "claim_status": "not_reported", "search_scope": "All extracted paragraphs",
                             "section_path": [], "contract_fields": ["answer"], "evidence": []})
        invoke([sys.executable, str(SCRIPT_DIR / "record_note.py"), "--case", str(nullable_case),
                "--output", str(nullable_out), "--input", str(nullable_note), "--extracted", str(extracted)])
        nullable_answers = root / "nullable-answers.json"
        dump(nullable_answers, {"answer": None})
        invoke([sys.executable, str(SCRIPT_DIR / "finalize_case.py"), "--case", str(nullable_case),
                "--output", str(nullable_out), "--answers", str(nullable_answers), "--status", "success",
                "--extracted", str(extracted)])

        # Unresolved extraction pages need visual evidence or affected_pages documentation.
        unresolved_extract = root / "unresolved-extract"
        shutil.copytree(extracted, unresolved_extract)
        document = json.loads((unresolved_extract / "document.json").read_text(encoding="utf-8"))
        document["status"] = "partial"
        document["unresolved_low_text_pages"] = [1]
        dump(unresolved_extract / "document.json", document)
        invoke([sys.executable, str(SCRIPT_DIR / "validate_output.py"), "--case", str(case_path),
                "--output", str(baseline), "--extracted", str(unresolved_extract), "--final", "--require-success"], expected=1)
        unresolved_report = json.loads((baseline / "validation_report.json").read_text(encoding="utf-8"))
        check(any("unread S001 page 1" in error for error in unresolved_report["errors"]), "Unread page success rejection")

        # Invalid visual block IDs and duplicated conflict anchors fail at registration.
        visual_note = root / "visual.json"
        dump(visual_note, {"type": "task_answer", "title": "Visual", "content": "Synthetic visual observation",
                           "claim_status": "supported", "section_path": [], "evidence": [
                               {"source_id": "S001", "physical_page": 1, "block_id": "NOT-A-BLOCK", "quote": "",
                                "visual_verified": True, "kind": "figure"}]})
        invoke([sys.executable, str(SCRIPT_DIR / "record_note.py"), "--case", str(case_path),
                "--output", str(baseline), "--input", str(visual_note), "--extracted", str(extracted)], expected=2)
        conflict_note = root / "conflict.json"
        duplicate_evidence = {"source_id": "S001", "block_id": "S001:p0001:b0002",
                              "quote": "We ask whether a synthetic marker identifies group membership.", "kind": "paragraph"}
        dump(conflict_note, {"type": "task_answer", "title": "Conflict", "content": "Synthetic conflict",
                             "claim_status": "conflicting", "section_path": [],
                             "evidence": [duplicate_evidence, duplicate_evidence]})
        invoke([sys.executable, str(SCRIPT_DIR / "record_note.py"), "--case", str(case_path),
                "--output", str(baseline), "--input", str(conflict_note), "--extracted", str(extracted)], expected=2)

        # A render failure must invalidate, not preserve, an earlier passing report.
        stale = root / "stale"
        shutil.copytree(output, stale)  # output currently has a malformed-note failure report
        shutil.copytree(baseline, stale, dirs_exist_ok=True)
        (stale / "notes.jsonl").write_text("{not-json}\n", encoding="utf-8")
        invoke([sys.executable, str(SCRIPT_DIR / "finalize_case.py"), "--case", str(case_path),
                "--output", str(stale), "--status", "partial", "--extracted", str(extracted)], expected=1)
        stale_report = json.loads((stale / "validation_report.json").read_text(encoding="utf-8"))
        check(not stale_report["ok"] and stale_report["errors"] != ["Output changed; validation has not been rerun"],
              "Stale report invalidation")

    print("PASS: contract, text extraction, evidence, finalization, comparison, blocked, and resume tests")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

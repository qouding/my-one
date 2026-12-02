#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Turnkey input discovery + parsing + result envelope for weekly-skill.

The agent remains responsible for semantic answers. This script never invents an
answer: it auto-fills only fields directly supported by extracted metadata and
leaves every other requested field as null with an explicit uncertainty item.
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
from pathlib import Path
import re
import subprocess
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from parse_pdf import parse  # noqa: E402

PDF_KEYS = {"material", "materials", "pdf", "file", "files", "path", "paths",
            "document", "documents", "attachment", "attachments", "source", "url"}
META_ALIASES = {
    "title": {"title", "paper_title", "论文标题", "标题", "题目", "文献标题"},
    "authors": {"authors", "author", "作者", "论文作者"},
    "abstract": {"abstract", "摘要", "论文摘要"},
    "keywords": {"keywords", "keyword", "关键词", "关键字"},
    "doi": {"doi", "DOI"},
}


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc).isoformat().replace("+00:00", "Z")


def load_json(path):
    try:
        return json.loads(Path(path).read_text(encoding="utf-8"))
    except Exception:
        return {}


def deep_find(obj, wanted):
    if isinstance(obj, dict):
        for key, value in obj.items():
            if key in wanted:
                return value
            found = deep_find(value, wanted)
            if found is not None:
                return found
    elif isinstance(obj, list):
        for value in obj:
            found = deep_find(value, wanted)
            if found is not None:
                return found
    return None


def contract_fields(case, task_text):
    """Extract requested field names from common JSON-schema/list contracts."""
    contract = deep_find(case, {"output_contract", "outputContract"})
    if contract is None:
        # Prefer a fenced JSON object following the output_contract label.
        for match in re.finditer(r"output[_ ]contract.*?```(?:json)?\s*(\{.*?\})\s*```",
                                 task_text, re.I | re.S):
            try:
                contract = json.loads(match.group(1))
                break
            except Exception:
                continue
    if contract is None:
        return []

    def names(node):
        if isinstance(node, str):
            return [node]
        if isinstance(node, list):
            out = []
            for item in node:
                out.extend(names(item))
            return out
        if isinstance(node, dict):
            if isinstance(node.get("properties"), dict):
                return list(node["properties"])
            for key in ("fields", "required_fields", "outputs", "keys"):
                if key in node:
                    return names(node[key])
            if any(k in node for k in ("name", "key", "field")):
                for key in ("name", "key", "field"):
                    if isinstance(node.get(key), str):
                        return [node[key]]
            # A direct {field: description/schema} mapping.
            ignored = {"type", "description", "required", "additionalProperties",
                       "title", "$schema", "items"}
            return [k for k in node if k not in ignored]
        return []

    # Preserve order while removing duplicates.
    return list(dict.fromkeys(x for x in names(contract) if isinstance(x, str) and x.strip()))


def resolve_pdf(value, input_dir):
    if not isinstance(value, str) or ".pdf" not in value.lower():
        return None
    match = re.search(r"(?:/[^\s\"'<>\]]+)?[^\s\"'<>\]]*\.pdf", value, re.I)
    candidate = match.group(0) if match else value
    candidate = candidate.strip("`()[]{}.,;")
    paths = [Path(candidate)]
    if not Path(candidate).is_absolute():
        paths = [input_dir / candidate, Path("/input") / candidate, Path.cwd() / candidate]
    for path in paths:
        try:
            if path.is_file() and path.suffix.lower() == ".pdf":
                return str(path.resolve())
        except OSError:
            continue
    return None


def discover_pdfs(case, task_text, input_dir):
    found = []

    def walk(node, key_hint=""):
        if isinstance(node, dict):
            for key, value in node.items():
                walk(value, key)
        elif isinstance(node, list):
            for value in node:
                walk(value, key_hint)
        elif isinstance(node, str) and (key_hint in PDF_KEYS or ".pdf" in node.lower()):
            path = resolve_pdf(node, input_dir)
            if path:
                found.append(path)

    walk(case)
    for token in re.findall(r"[^\s`\"'<>\[\]]+\.pdf", task_text, re.I):
        path = resolve_pdf(token, input_dir)
        if path:
            found.append(path)
    for path in sorted(input_dir.rglob("*.pdf")):
        found.append(str(path.resolve()))
    return list(dict.fromkeys(found))


def initial_envelope(case_id, fields, reason):
    answers = {field: None for field in fields}
    result = {
        "case_id": case_id,
        "status": "partial",
        "status_reason": reason,
        "output_contract": answers,
        "evidence": {},
        "result": {},
        "parsed": {},
        "sources": [],
        "uncertainty": [{"item": field, "issue": "awaiting evidence-backed completion",
                         "level": "medium"} for field in fields],
        "change_log": [{"time": utcnow(), "action": "initialized result.json", "reason": reason}],
    }
    for field, value in answers.items():
        result[field] = value
    return result


def write_json(path, data):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")


def metadata_answers(fields, parsed):
    metadata = parsed.get("metadata", {})
    answers, evidence = {}, {}
    for field in fields:
        normalized = field.strip().lower().replace("-", "_").replace(" ", "_")
        for canonical, aliases in META_ALIASES.items():
            if field.strip() in aliases or normalized in {x.lower() for x in aliases}:
                value = metadata.get(canonical)
                if value not in (None, "", []):
                    answers[field] = value
                    loc = metadata.get(f"{canonical}_source")
                    if loc:
                        evidence[field] = loc
                break
    return answers, evidence


def main():
    ap = argparse.ArgumentParser(description="Discover and parse one weekly-skill case")
    ap.add_argument("--input-dir", default="/input")
    ap.add_argument("--work-dir", default="/app/work")
    ap.add_argument("--output-dir", default="/app/output")
    ap.add_argument("--pdf", help="explicit PDF path; otherwise discovered from case/task")
    ap.add_argument("--lang", default="eng+chi_sim")
    ap.add_argument("--no-ocr", action="store_true")
    args = ap.parse_args()

    input_dir, work_dir, output_dir = Path(args.input_dir), Path(args.work_dir), Path(args.output_dir)
    work_dir.mkdir(parents=True, exist_ok=True)
    output_dir.mkdir(parents=True, exist_ok=True)
    case = load_json(input_dir / "case.json")
    try:
        task_text = (input_dir / "task.md").read_text(encoding="utf-8")
    except Exception:
        task_text = ""
    case_id = deep_find(case, {"case_id", "caseId", "id"}) or "unknown-case"
    fields = contract_fields(case, task_text)
    out_path = output_dir / "result.json"

    # Contract-valid, honest partial output exists before any fragile operation.
    write_json(out_path, initial_envelope(case_id, fields, "input discovered; PDF parsing pending"))
    pdfs = [str(Path(args.pdf).resolve())] if args.pdf else discover_pdfs(case, task_text, input_dir)
    pdfs = [p for p in pdfs if Path(p).is_file()]
    if not pdfs:
        envelope = initial_envelope(case_id, fields, "no readable PDF material found in /input")
        envelope["status"] = "unanswerable"
        envelope["uncertainty"].append({"item": "material", "issue": "PDF not found", "level": "high"})
        write_json(out_path, envelope)
        print(f"wrote {out_path}; no PDF found", file=sys.stderr)
        return 2

    primary = pdfs[0]
    parsed = parse(primary, lang=args.lang, use_ocr=not args.no_ocr,
                   logger=lambda m: print(f"[run_case] {m}", file=sys.stderr))
    parse_path = work_dir / "parse.json"
    write_json(parse_path, parsed)
    write_json(work_dir / "input_manifest.json", {
        "case_id": case_id, "primary_pdf": primary, "all_pdfs": pdfs,
        "requested_fields": fields, "task_md": str(input_dir / "task.md"),
    })

    answers, evidence = metadata_answers(fields, parsed)
    # Preserve null placeholders for every requested field, never drop a key.
    answers = {field: answers.get(field) for field in fields}
    answers_path, evidence_path = work_dir / "answers.json", work_dir / "evidence.json"
    write_json(answers_path, answers)
    write_json(evidence_path, evidence)

    stats = parsed.get("stats", {})
    missing = [field for field, value in answers.items() if value in (None, "", [])]
    unreadable = not stats.get("pages") or not stats.get("characters")
    scanned_failed = bool(stats.get("scanned_pages")) and not stats.get("ocr_used")
    if unreadable:
        status, reason = "failed", "no usable PDF text layer or OCR text was extracted"
    elif missing or scanned_failed:
        reasons = []
        if missing:
            reasons.append("semantic answer fields awaiting completion: " + ", ".join(missing))
        if scanned_failed:
            reasons.append("some scanned pages could not be OCR'd")
        status, reason = "partial", "; ".join(reasons)
    else:
        status, reason = "success", "deterministic extraction completed; semantic review still recommended"

    cmd = [sys.executable, str(HERE / "build_result.py"), "--parse", str(parse_path),
           "--case-id", str(case_id), "--out", str(out_path), "--status", status,
           "--status-reason", reason, "--extra", str(answers_path),
           "--evidence", str(evidence_path),
           "--note", "run_case.py deterministic extraction; null fields are intentionally unanswered"]
    subprocess.run(cmd, check=True)
    print(json.dumps({
        "result": str(out_path), "parse": str(parse_path), "answers_to_edit": str(answers_path),
        "evidence_to_edit": str(evidence_path), "status": status, "requested_fields": fields,
        "missing_fields": missing, "backend": stats.get("backend"),
        "pages": stats.get("pages"), "characters": stats.get("characters"),
    }, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

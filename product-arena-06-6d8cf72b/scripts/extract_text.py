#!/usr/bin/env python3
"""Adapt UTF-8 text/Markdown/CSV/JSON material to the PDF evidence layout."""
from __future__ import annotations

import argparse
import json
import re
import time
from pathlib import Path

from common import save_json, sha256_file, utc_now, write_jsonl
from extract_pdf import heading_candidate


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("material")
    parser.add_argument("--output", required=True)
    parser.add_argument("--doc-id", default="S001")
    parser.add_argument("--min-chars", type=int, default=1)
    args = parser.parse_args()
    started = time.monotonic()
    path = Path(args.material).resolve()
    output = Path(args.output)
    output.mkdir(parents=True, exist_ok=True)
    page_records, block_records, headings = [], [], []
    digest = ""
    warnings: list[str] = []
    commands: list[dict[str, object]] = []

    def save_all(status: str, low_text: list[int]) -> None:
        elapsed = round(time.monotonic() - started, 3)
        save_json(output / "document.json", {
            "source_id": args.doc_id, "file_name": path.name, "path": str(path), "sha256": digest,
            "page_count": len(page_records), "pdf_info": {}, "status": status,
            "low_text_pages": low_text, "unresolved_low_text_pages": low_text,
            "ocr_pages_requested": [], "ocr_pages_completed": [], "ocr_pages_not_processed": [],
            "warnings": warnings, "created_at": utc_now(), "elapsed_seconds": elapsed,
        })
        write_jsonl(output / "pages.jsonl", page_records)
        write_jsonl(output / "blocks.jsonl", block_records)
        write_jsonl(output / "heading_candidates.jsonl", headings)
        save_json(output / "extraction_manifest.json", {
            "source_id": args.doc_id, "pdf_sha256": digest, "commands": commands,
            "ocr_mode": "never", "ocr_pages_requested": [], "ocr_pages_completed": [],
            "ocr_pages_not_processed": [], "warnings": warnings, "block_count": len(block_records),
            "heading_candidate_count": len(headings), "created_at": utc_now(), "elapsed_seconds": elapsed,
        })

    if not path.is_file():
        warnings.append(f"Material not found: {path}")
        save_all("blocked", [])
        print(json.dumps({"ok": False, "status": "blocked", "warnings": warnings}, ensure_ascii=False))
        return 2
    try:
        text = path.read_text(encoding="utf-8")
    except UnicodeError as error:
        warnings.append(f"Material is not UTF-8: {error}")
        save_all("blocked", [])
        print(json.dumps({"ok": False, "status": "blocked", "warnings": warnings}, ensure_ascii=False))
        return 2
    digest = sha256_file(path)
    commands.append({"command": ["read_utf8", str(path)], "returncode": 0})

    pages = text.split("\f")
    if pages and not pages[-1].strip():
        pages.pop()
    pages = pages or [""]
    low_text = []
    for page_number, page_text in enumerate(pages, 1):
        page_text = page_text.strip()
        character_count = len(re.sub(r"\s+", "", page_text))
        if character_count < args.min_chars:
            low_text.append(page_number)
        page_records.append({
            "source_id": args.doc_id, "page": page_number, "physical_page": page_number,
            "printed_page": None, "text": page_text, "character_count": character_count,
            "extraction_method": "utf8-text", "ocr_needed": False, "ocr_completed": False,
            "width_points": None, "height_points": None,
        })
        paragraphs = [part.strip() for part in re.split(r"\n\s*\n", page_text) if part.strip()]
        if not paragraphs and page_text:
            paragraphs = [page_text]
        for index, paragraph in enumerate(paragraphs, 1):
            block_id = f"{args.doc_id}:p{page_number:04d}:b{index:04d}"
            block_records.append({
                "block_id": block_id, "source_id": args.doc_id, "page": page_number,
                "reading_order": index, "bbox": None, "text": paragraph,
                "lines": paragraph.splitlines(), "extraction_method": "utf8-text",
            })
            heading = heading_candidate(paragraph)
            if heading:
                headings.append({"heading_candidate": heading, "source_id": args.doc_id,
                                 "page": page_number, "block_id": block_id,
                                 "confidence": "candidate_only_requires_reading_confirmation"})
    if low_text:
        warnings.append(f"Pages below the text threshold: {low_text}")
    status = "partial" if low_text else "success"
    save_all(status, low_text)
    print(json.dumps({"ok": status == "success", "status": status, "source_id": args.doc_id,
                      "pages": len(page_records), "blocks": len(block_records),
                      "warnings": warnings, "output": str(output)}, ensure_ascii=False))
    return 0 if status == "success" else 3


if __name__ == "__main__":
    raise SystemExit(main())

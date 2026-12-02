#!/usr/bin/env python3
"""Extract page text and coordinate blocks with bounded, incrementally saved OCR fallback.

Native artifacts are saved before optional OCR. OCR never consumes the whole reading
budget, and every incomplete page remains explicit in document.json.
"""
from __future__ import annotations

import argparse
import json
import re
import shutil
import subprocess
import sys
import tempfile
import time
import xml.etree.ElementTree as ET
from pathlib import Path
from typing import Any

from common import save_json, sha256_file, utc_now, write_jsonl


def run(command: list[str], timeout: int | float) -> subprocess.CompletedProcess[str]:
    try:
        return subprocess.run(command, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=max(1, timeout), check=False)
    except subprocess.TimeoutExpired:
        return subprocess.CompletedProcess(command, 124, "", f"Command timed out after {timeout:.1f} seconds")
    except OSError as error:
        return subprocess.CompletedProcess(command, 127, "", f"Command could not be executed: {error}")


def parse_info(text: str) -> dict[str, str]:
    info: dict[str, str] = {}
    for line in text.splitlines():
        if ":" in line:
            key, value = line.split(":", 1)
            info[key.strip()] = value.strip()
    return info


def bbox_number(element: ET.Element, name: str) -> float | None:
    try:
        return float(element.attrib[name])
    except (KeyError, ValueError):
        return None


def extract_bbox(path: Path, timeout: float) -> tuple[list[dict[str, Any]], str | None]:
    with tempfile.TemporaryDirectory(prefix="literature-bbox-") as directory:
        target = Path(directory) / "bbox.xhtml"
        completed = run(["pdftotext", "-bbox-layout", "-enc", "UTF-8", str(path), str(target)], timeout)
        if completed.returncode != 0 or not target.exists():
            return [], completed.stderr.strip() or "bbox extraction failed"
        try:
            root = ET.parse(target).getroot()
        except ET.ParseError as error:
            return [], f"bbox XML parse error: {error}"
        pages: list[dict[str, Any]] = []
        for page_number, page in enumerate(root.findall(".//{*}page"), 1):
            blocks = []
            for block in page.findall(".//{*}block"):
                lines = []
                for line in block.findall(".//{*}line"):
                    words = ["".join(word.itertext()) for word in line.findall(".//{*}word")]
                    line_text = " ".join(word for word in words if word)
                    if line_text:
                        lines.append(line_text)
                text = "\n".join(lines).strip()
                if not text:
                    continue
                coordinates = [bbox_number(block, key) for key in ("xMin", "yMin", "xMax", "yMax")]
                blocks.append({
                    "page": page_number, "reading_order": len(blocks) + 1,
                    "bbox": coordinates if all(value is not None for value in coordinates) else None,
                    "text": text, "lines": lines, "extraction_method": "pdftotext-bbox-layout",
                })
            pages.append({
                "page": page_number, "width": bbox_number(page, "width"),
                "height": bbox_number(page, "height"), "blocks": blocks,
            })
        return pages, None


NUMBERED_HEADING = re.compile(r"^(?:[1-9]\d*(?:\.\d+){0,5}[.)]?\s+|第[一二三四五六七八九十百0-9]+[章节篇]\s*)(\S.{0,180})$")
NAMED_HEADING = re.compile(
    r"^(?:abstract|summary|introduction|background|related work|methods?|methodology|materials and methods|"
    r"experimental(?: section)?|results?(?: and discussion)?|discussion|conclusions?|limitations?|"
    r"references|acknowledg(?:e)?ments|appendix|supplementary (?:material|information)|"
    r"摘要|引言|绪论|研究方法|方法|实验|结果|结果与讨论|讨论|结论|局限性|参考文献|附录)$", re.IGNORECASE,
)


def heading_candidate(text: str) -> str | None:
    lines = [line.strip() for line in text.splitlines() if line.strip()]
    if not lines or len(lines) > 3:
        return None
    candidate = " ".join(lines).strip()
    if len(candidate) <= 200 and (NUMBERED_HEADING.match(candidate) or NAMED_HEADING.match(candidate)):
        return candidate
    return None


def parse_page_spec(spec: str, page_count: int) -> list[int]:
    pages: set[int] = set()
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        if "-" in part:
            start_text, end_text = part.split("-", 1)
            start, end = int(start_text), int(end_text)
            if start < 1 or end < 1 or start > page_count or end > page_count:
                raise ValueError(f"Page range outside 1..{page_count}: {part}")
            pages.update(range(min(start, end), max(start, end) + 1))
        else:
            page = int(part)
            if page < 1 or page > page_count:
                raise ValueError(f"Page outside 1..{page_count}: {page}")
            pages.add(page)
    return sorted(pages)


def available_ocr_language(explicit: str | None, timeout: float) -> str:
    if explicit:
        return explicit
    completed = run(["tesseract", "--list-langs"], timeout=timeout)
    languages = []
    for line in completed.stdout.splitlines() if completed.returncode == 0 else []:
        language = line.strip()
        if language and not language.lower().startswith("list of") and language != "osd" and re.fullmatch(r"[A-Za-z0-9_+-]+", language):
            languages.append(language)
    selected = [language for language in ("eng", "chi_sim") if language in languages]
    return "+".join(selected) or (sorted(languages)[0] if languages else "eng")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf")
    parser.add_argument("--output", required=True)
    parser.add_argument("--work", default="/app/work")
    parser.add_argument("--doc-id", default="S001")
    parser.add_argument("--ocr", choices=("auto", "never", "force"), default="never")
    parser.add_argument("--ocr-pages", help="Comma/range list such as 2,5-7; limits OCR to these pages")
    parser.add_argument("--ocr-lang", help="Tesseract language code, e.g. eng or eng+chi_sim")
    parser.add_argument("--ocr-max-pages", type=int, default=6)
    parser.add_argument("--min-chars", type=int, default=30)
    parser.add_argument("--timeout", type=float, default=90, help="Cap for each native extraction command")
    parser.add_argument("--deadline-seconds", type=float, default=240, help="Whole-extraction budget, including OCR")
    args = parser.parse_args()

    started = time.monotonic()
    path = Path(args.pdf).resolve()
    output, work = Path(args.output), Path(args.work)
    output.mkdir(parents=True, exist_ok=True)
    work.mkdir(parents=True, exist_ok=True)
    command_records: list[dict[str, Any]] = []
    digest = ""

    def remaining() -> float:
        return max(0.0, args.deadline_seconds - (time.monotonic() - started))

    def bounded(command: list[str], cap: float) -> subprocess.CompletedProcess[str]:
        if remaining() <= 8:
            return subprocess.CompletedProcess(command, 124, "", "Extraction deadline reserve reached")
        command_started = time.monotonic()
        completed = run(command, min(cap, remaining() - 8))
        command_records.append({"command": command, "returncode": completed.returncode,
                                "elapsed_seconds": round(time.monotonic() - command_started, 3)})
        return completed

    info: dict[str, str] = {}
    page_records: list[dict[str, Any]] = []
    block_records: list[dict[str, Any]] = []
    heading_records: list[dict[str, Any]] = []
    warnings: list[str] = []
    ocr_requested: list[int] = []
    ocr_not_processed: list[int] = []
    ocr_text: dict[int, str] = {}

    def save_all(status: str, low_text_pages: list[int], unresolved: list[int]) -> None:
        save_json(output / "document.json", {
            "source_id": args.doc_id, "file_name": path.name, "path": str(path),
            "sha256": digest, "page_count": len(page_records),
            "pdf_info": info, "status": status, "low_text_pages": low_text_pages,
            "unresolved_low_text_pages": unresolved, "ocr_pages_requested": ocr_requested,
            "ocr_pages_completed": sorted(ocr_text), "ocr_pages_not_processed": ocr_not_processed,
            "warnings": warnings, "created_at": utc_now(), "elapsed_seconds": round(time.monotonic() - started, 3),
        })
        write_jsonl(output / "pages.jsonl", page_records)
        write_jsonl(output / "blocks.jsonl", block_records)
        write_jsonl(output / "heading_candidates.jsonl", heading_records)
        save_json(output / "extraction_manifest.json", {
            "source_id": args.doc_id, "pdf_sha256": digest,
            "commands": command_records,
            "ocr_mode": args.ocr, "ocr_pages_requested": ocr_requested,
            "ocr_pages_completed": sorted(ocr_text), "ocr_pages_not_processed": ocr_not_processed,
            "warnings": warnings, "block_count": len(block_records),
            "heading_candidate_count": len(heading_records), "deadline_seconds": args.deadline_seconds,
            "elapsed_seconds": round(time.monotonic() - started, 3), "created_at": utc_now(),
        })

    if not path.is_file():
        warnings.append(f"PDF not found: {path}")
        save_all("blocked", [], [])
        print(f"ERROR: PDF not found: {path}", file=sys.stderr)
        return 2

    digest = sha256_file(path)
    info_result = bounded(["pdfinfo", str(path)], 45)
    if info_result.returncode != 0:
        warnings.append("pdfinfo failed: " + info_result.stderr.strip())
        save_all("blocked", [], [])
        print(f"ERROR: {warnings[-1]}", file=sys.stderr)
        return 2
    info = parse_info(info_result.stdout)
    try:
        page_count = int(info.get("Pages", "0"))
    except ValueError:
        page_count = 0
    if page_count <= 0:
        warnings.append("Could not determine a positive PDF page count")
        save_all("blocked", [], [])
        print(f"ERROR: {warnings[-1]}", file=sys.stderr)
        return 2

    text_result = bounded(["pdftotext", "-layout", "-enc", "UTF-8", str(path), "-"], args.timeout)
    if text_result.returncode != 0:
        warnings.append("pdftotext failed: " + text_result.stderr.strip())
        save_all("blocked", [], [])
        print(f"ERROR: {warnings[-1]}; record a blocked/partial result", file=sys.stderr)
        return 2
    layout_pages = text_result.stdout.split("\f")
    if layout_pages and not layout_pages[-1].strip():
        layout_pages.pop()
    layout_pages.extend([""] * (page_count - len(layout_pages)))
    layout_pages = layout_pages[:page_count]

    bbox_pages, bbox_warning = extract_bbox(path, min(args.timeout, max(1, remaining() - 8))) if remaining() > 8 else ([], "Deadline before bbox extraction")
    if bbox_warning:
        warnings.append(bbox_warning)

    low_text_pages: list[int] = []
    for page in range(1, page_count + 1):
        layout_text = layout_pages[page - 1].strip()
        page_info = bbox_pages[page - 1] if page <= len(bbox_pages) else {}
        blocks = [dict(block) for block in page_info.get("blocks", [])]
        # Coordinate-block order avoids the row-wise interleaving common in two-column -layout text.
        native_text = "\n\n".join(block["text"] for block in blocks) if blocks else layout_text
        if not blocks and layout_text:
            blocks = [{"page": page, "reading_order": 1, "bbox": None, "text": layout_text,
                       "lines": layout_text.splitlines(), "extraction_method": "pdftotext-layout-fallback"}]
        if len(re.sub(r"\s+", "", native_text)) < args.min_chars:
            low_text_pages.append(page)
        page_records.append({
            "source_id": args.doc_id, "page": page, "physical_page": page, "printed_page": None,
            "text": native_text, "character_count": len(re.sub(r"\s+", "", native_text)),
            "extraction_method": "pdftotext-bbox-layout" if page_info.get("blocks") else "pdftotext-layout",
            "ocr_needed": page in low_text_pages, "ocr_completed": False,
            "width_points": page_info.get("width"), "height_points": page_info.get("height"),
        })
        for block_index, block in enumerate(blocks, 1):
            block_id = f"{args.doc_id}:p{page:04d}:b{block_index:04d}"
            block_records.append({"block_id": block_id, "source_id": args.doc_id, **block})
            heading = heading_candidate(block.get("text", ""))
            if heading:
                heading_records.append({"heading_candidate": heading, "source_id": args.doc_id, "page": page,
                                        "block_id": block_id, "confidence": "candidate_only_requires_reading_confirmation"})
    # Save usable native artifacts before any optional OCR.
    save_all("partial" if low_text_pages or bbox_warning else "success", low_text_pages, low_text_pages)

    if args.ocr != "never":
        if args.ocr_pages:
            try:
                selected = parse_page_spec(args.ocr_pages, page_count)
            except ValueError as error:
                parser.error(str(error))
        else:
            selected = list(range(1, page_count + 1)) if args.ocr == "force" else low_text_pages
        ocr_requested = selected
        allowed = selected[:max(0, args.ocr_max_pages)]
        ocr_not_processed = selected[max(0, args.ocr_max_pages):]
        if ocr_not_processed:
            warnings.append(f"OCR page cap {args.ocr_max_pages}; not processed: {ocr_not_processed}")
        if allowed:
            if not shutil.which("tesseract") or not shutil.which("pdftoppm"):
                ocr_not_processed.extend(page for page in allowed if page not in ocr_not_processed)
                warnings.append("OCR requested but tesseract or pdftoppm is unavailable")
            else:
                language = available_ocr_language(args.ocr_lang, max(1, min(15, remaining() - 8)))
                with tempfile.TemporaryDirectory(prefix="literature-ocr-", dir=str(work)) as directory:
                    for page in allowed:
                        if remaining() <= 12:
                            ocr_not_processed.append(page)
                            continue
                        prefix = Path(directory) / f"page-{page:04d}"
                        rendered = bounded(["pdftoppm", "-f", str(page), "-l", str(page), "-r", "180",
                                            "-singlefile", "-png", str(path), str(prefix)], 40)
                        image = prefix.with_suffix(".png")
                        if rendered.returncode != 0 or not image.exists():
                            ocr_not_processed.append(page)
                            continue
                        recognized = bounded(["tesseract", str(image), "stdout", "-l", language], 40)
                        if recognized.returncode != 0 or not recognized.stdout.strip():
                            ocr_not_processed.append(page)
                            continue
                        text = recognized.stdout.strip()
                        ocr_text[page] = text
                        page_record = page_records[page - 1]
                        page_record["text"] = (page_record["text"] + "\n\n[OCR]\n" + text).strip()
                        page_record["character_count"] = len(re.sub(r"\s+", "", page_record["text"].replace("[OCR]", "")))
                        page_record["ocr_completed"] = True
                        page_record["extraction_method"] += "+tesseract"
                        new_block = {"page": page, "reading_order": 0, "bbox": None, "text": text,
                                     "lines": text.splitlines(), "extraction_method": "tesseract-ocr"}
                        existing = [b for b in block_records if b["page"] == page]
                        block_id = f"{args.doc_id}:p{page:04d}:b{len(existing) + 1:04d}"
                        new_block["reading_order"] = len(existing) + 1
                        block_records.append({"block_id": block_id, "source_id": args.doc_id, **new_block})
                        # Persist each OCR page so interruption retains completed work.
                        unresolved_now = [record["page"] for record in page_records
                                          if record["character_count"] < args.min_chars]
                        save_all("partial", low_text_pages, unresolved_now)

    ocr_not_processed = sorted(set(ocr_not_processed))
    unresolved = [record["page"] for record in page_records if record["character_count"] < args.min_chars]
    incomplete_ocr = bool(ocr_not_processed) or (args.ocr != "never" and bool(set(ocr_requested) - set(ocr_text)))
    if unresolved:
        warnings.append(f"Pages remain below the text threshold after extraction: {unresolved}")
    if incomplete_ocr:
        warnings.append(f"Requested OCR was incomplete; not processed or no usable text: {sorted(set(ocr_requested) - set(ocr_text))}")
    status = "partial" if unresolved or incomplete_ocr or bbox_warning else "success"
    save_all(status, low_text_pages, unresolved)
    print(json.dumps({
        "ok": status == "success", "status": status, "source_id": args.doc_id, "pages": page_count,
        "blocks": len(block_records), "heading_candidates": len(heading_records),
        "low_text_pages": low_text_pages, "unresolved_low_text_pages": unresolved,
        "ocr_pages_requested": ocr_requested, "ocr_pages_completed": sorted(ocr_text),
        "ocr_pages_not_processed": ocr_not_processed, "warnings": warnings,
        "elapsed_seconds": round(time.monotonic() - started, 3), "output": str(output),
    }, ensure_ascii=False, indent=2))
    return 0 if status == "success" else 3


if __name__ == "__main__":
    raise SystemExit(main())

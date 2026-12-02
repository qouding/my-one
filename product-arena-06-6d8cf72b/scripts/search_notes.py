#!/usr/bin/env python3
"""Search reusable notes and print their evidence locators without extra dependencies."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from common import normalize_text, read_jsonl


def searchable(note: dict[str, Any]) -> str:
    parts: list[str] = []
    for key in ("title", "content", "canonical_key"):
        value = note.get(key)
        if isinstance(value, str):
            parts.append(value)
        elif isinstance(value, (dict, list)):
            parts.append(json.dumps(value, ensure_ascii=False))
    for key in ("aliases", "tags", "section_path"):
        value = note.get(key)
        if isinstance(value, list):
            parts.extend(str(item) for item in value)
    return normalize_text(" ".join(parts)).casefold()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="+", help="Search terms; all terms must match by default")
    parser.add_argument("--output", default="/app/output")
    parser.add_argument("--mode", choices=("all", "any"), default="all")
    parser.add_argument("--type", dest="note_type")
    parser.add_argument("--status", dest="claim_status")
    parser.add_argument("--section", help="Case-insensitive substring of the section path")
    parser.add_argument("--limit", type=int, default=20)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")

    output = Path(args.output)
    notes = read_jsonl(output / "notes.jsonl")
    evidence = {record.get("evidence_id"): record for record in read_jsonl(output / "evidence.jsonl")}
    terms = [normalize_text(term).casefold() for term in args.query if normalize_text(term)]
    if not terms:
        parser.error("Query terms cannot be empty")

    hits = []
    for note in notes:
        if args.note_type and note.get("type") != args.note_type:
            continue
        if args.claim_status and note.get("claim_status") != args.claim_status:
            continue
        section_path = " > ".join(str(item) for item in note.get("section_path", []))
        if args.section and args.section.casefold() not in section_path.casefold():
            continue
        linked_evidence_text = " ".join(
            str(evidence[eid].get("quote", ""))
            for eid in note.get("evidence_ids", []) if eid in evidence
        )
        haystack = normalize_text(searchable(note) + " " + linked_evidence_text).casefold()
        matches = [term in haystack for term in terms]
        if (args.mode == "all" and not all(matches)) or (args.mode == "any" and not any(matches)):
            continue
        title = normalize_text(str(note.get("title", ""))).casefold()
        aliases = normalize_text(" ".join(map(str, note.get("aliases", [])))).casefold()
        score = sum(4 * (term in title) + 2 * (term in aliases) + (term in haystack) for term in terms)
        content_value = note.get("content", "")
        content = content_value if isinstance(content_value, str) else json.dumps(content_value, ensure_ascii=False)
        first_position = min((content.casefold().find(term) for term in terms if content.casefold().find(term) >= 0), default=0)
        snippet = content[max(0, first_position - 60):first_position + 220].replace("\n", " ")
        hits.append((score, note, snippet))

    hits.sort(key=lambda item: (-item[0], str(item[1].get("note_id", ""))))
    selected = hits[:args.limit]
    if args.as_json:
        payload = []
        for score, note, snippet in selected:
            payload.append({
                "score": score,
                "note": {key: value for key, value in note.items() if key != "_line"},
                "snippet": snippet,
                "evidence": [{key: value for key, value in evidence[eid].items() if key != "_line"}
                             for eid in note.get("evidence_ids", []) if eid in evidence],
            })
        print(json.dumps({"query": terms, "hit_count": len(hits), "returned": payload}, ensure_ascii=False, indent=2))
        return 0

    print(f"Matches: {len(hits)}; showing {len(selected)}")
    for score, note, snippet in selected:
        print(f"\n[{note.get('note_id')}] {note.get('title')}  (score={score})")
        print(f"type={note.get('type')} status={note.get('claim_status')} section={section_path_for(note)}")
        print(snippet)
        for evidence_id in note.get("evidence_ids", []):
            item = evidence.get(evidence_id)
            if not item:
                print(f"  {evidence_id}: MISSING")
                continue
            locator = item.get("locator", {})
            print(
                f"  {evidence_id}: {item.get('source_id')} physical p.{locator.get('physical_page', locator.get('page'))}, "
                f"{locator.get('kind', 'text')}, block={locator.get('block_id')}\n"
                f"    “{item.get('quote', '[visual evidence]')}”"
            )
    return 0


def section_path_for(note: dict[str, Any]) -> str:
    return " > ".join(str(item) for item in note.get("section_path", [])) or "[unassigned]"


if __name__ == "__main__":
    raise SystemExit(main())

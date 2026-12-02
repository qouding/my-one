#!/usr/bin/env python3
"""Find source blocks before writing notes; print exact block IDs for evidence records."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

from common import normalize_text, read_jsonl


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("query", nargs="+", help="All terms must match by default")
    parser.add_argument("--extracted", required=True, help="Extraction directory containing blocks.jsonl")
    parser.add_argument("--mode", choices=("all", "any"), default="all")
    parser.add_argument("--page", type=int, action="append", help="Restrict to a physical page; repeatable")
    parser.add_argument("--limit", type=int, default=12)
    parser.add_argument("--json", action="store_true", dest="as_json")
    args = parser.parse_args()
    blocks = read_jsonl(Path(args.extracted) / "blocks.jsonl")
    terms = [normalize_text(term).casefold() for term in args.query if normalize_text(term)]
    pages = set(args.page or [])
    hits = []
    for block in blocks:
        if pages and block.get("page") not in pages:
            continue
        text = normalize_text(block.get("text", ""))
        folded = text.casefold()
        matched = [term in folded for term in terms]
        if (args.mode == "all" and not all(matched)) or (args.mode == "any" and not any(matched)):
            continue
        hits.append({
            "block_id": block.get("block_id"), "source_id": block.get("source_id"),
            "physical_page": block.get("page"), "text": block.get("text", ""),
            "extraction_method": block.get("extraction_method"),
        })
        if len(hits) >= args.limit:
            break
    if args.as_json:
        print(json.dumps({"hit_count": len(hits), "returned": hits}, ensure_ascii=False, indent=2))
    else:
        print(f"Matches: {len(hits)} (showing at most {args.limit})")
        for hit in hits:
            print(f"\n{hit['block_id']} | physical p.{hit['physical_page']} | {hit['extraction_method']}\n{hit['text']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Dependency-free structural self-tests; optional real-PDF smoke test."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import parse_pdf as p  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--pdf", help="optional real PDF for a smoke test")
    args = ap.parse_args()
    fragments = [
        {"id": "e1", "page": 1, "bbox": [10, 10, 100, 30], "number": None,
         "unicode": "F1 = 2PR", "subsup": []},
        {"id": "e2", "page": 1, "bbox": [50, 20, 150, 40], "number": "1",
         "unicode": "P+R (1)", "subsup": []},
    ]
    merged_eq = p.merge_equation_fragments(fragments)
    assert len(merged_eq) == 1 and merged_eq[0]["number"] == "1"
    assert len(p.merge_equation_fragments([
        dict(fragments[0], number="1"), dict(fragments[1], number="2")])) == 2

    tables = [
        {"id": "t1", "page": 1, "bbox": [0, 0, 100, 100], "caption": "Table 1: Results",
         "rows": [["A", "B"], ["1", "2"]]},
        {"id": "t2", "page": 2, "bbox": [0, 0, 100, 100], "caption": "Table 1 (continued)",
         "rows": [["A", "B"], ["3", "4"]]},
    ]
    continued = p.merge_cross_page_tables(tables)
    assert len(continued) == 1
    assert continued[0]["rows"] == [["A", "B"], ["1", "2"], ["3", "4"]]
    assert continued[0]["pages"] == [1, 2]
    assert len(p.merge_cross_page_tables([
        dict(tables[0]), dict(tables[1], caption="Table 2: Other")])) == 2

    spans = p.compute_col_row_spans([["Group", "", "Value"], ["a", "x", "1"], ["b", "", "2"]])
    assert any(s["type"] == "colspan" for s in spans)
    assert any(s["type"] == "rowspan" for s in spans)

    blocks = [
        {"id": "b1", "role": "body", "type": "text", "order": 0, "page": 1,
         "bbox": [0, 0, 1, 1], "text": "A sentence that continues"},
        {"id": "b2", "role": "body", "type": "text", "order": 1, "page": 2,
         "bbox": [0, 0, 1, 1], "text": "across the page."},
    ]
    assert len(p.build_paragraphs(blocks)) == 1
    blocks[0]["text"] = "A complete sentence."
    assert len(p.build_paragraphs(blocks)) == 2
    assert len(p._split_footnote_text("∗Equal contribution. †Corresponding author.")) == 2

    smoke = None
    if args.pdf:
        smoke = p.parse(args.pdf, use_ocr=False, logger=lambda m: None)
        assert smoke["stats"]["pages"] >= 1
        assert smoke["stats"]["characters"] > 0
    print(json.dumps({"valid": True, "structural_tests": 7,
                      "pdf_smoke": smoke["stats"] if smoke else None}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

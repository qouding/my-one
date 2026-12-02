#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
scientific-pdf-parser — layout-aware structural parser for academic PDFs.

Extracts, in document reading order, with page/bbox provenance:
  * metadata (title, authors, abstract, keywords, DOI)
  * section hierarchy (multi-level, numbered or unnumbered)
  * text blocks / paragraphs
  * tables (bordered grid + borderless) as Markdown / HTML + structured rows
  * figures and their captions
  * display equations with sub/superscript flags
  * footnotes, headers/footers, references

Design goals (mapped to the four quality axes of the reading challenge):
  提得全  — every span is kept, headers/footers are separated, not merged into body.
  排得对  — column-aware reading order (single / two / multi-column), no column mixing.
  拆得清  — headings, table cells (with row/col span), formulas (sub/sup, Greek) are structured.
  核得回  — every block carries page + bbox; unreadable parts are flagged, never guessed.

Backends are tried in order and degrade gracefully:
  PyMuPDF (best layout) -> pdfplumber (layout + borderless tables) -> pdftotext -bbox-layout.
OCR (tesseract) is invoked for pages without a usable text layer when available.

Usage:
  python parse_pdf.py INPUT.pdf --out result.json [--lang en|zh|en+zh] [--ocr]
"""
from __future__ import annotations

import argparse
import html
import json
import re
import subprocess
import sys
import unicodedata
from collections import Counter, defaultdict

# ----------------------------------------------------------------------------
# Unicode / math helpers
# ----------------------------------------------------------------------------

MATH_CHARS = set(
    "∑∫∏√∂∇∆∞≈≠≤≥±×÷∈∉⊂⊆∪∩→←↔⇒⇐⇔·∘∙⋅"
    "αβγδεζηθικλμνξοπρστυφχψωΓΔΘΛΞΠΣΦΨΩ"
    "ℓℏℝℂℕℤ°′″‰½¼¾⁻¹²³"
)

SECTION_RE = re.compile(
    r"^\s*((\d+(\.\d+)*[\.\)]?)|([IVX]+\.)|(第[一二三四五六七八九十百\d]+[章节部分])|"
    r"(Abstract|Keywords|Introduction|Method|Methods|Results|Discussion|Conclusion|"
    r"Conclusions|References|Bibliography|Appendix|Acknowledg|Acknowledgment|Acknowledgements|"
    r"摘要|关键词|引言|绪论|方法|结果|讨论|结论|参考文献|致谢|附录|相关工作))",
    re.IGNORECASE,
)

REF_MARK_RE = re.compile(
    r"^\s*\[\d+\]\s|^\s*\d{1,3}\.\s+[A-Z]|^\s*\(\d{4}\)\s|"
    r"^\s*[A-Z][A-Za-z\-]+,\s+[A-Z]\.\s+", re.IGNORECASE
)

CAPTION_RE = re.compile(
    r"^\s*(Fig(ure)?\.?|Table|Tab\.?|Scheme|Eq(uation)?\.?|图|表|公式)\s*[\dIVX]+", re.IGNORECASE
)

# Content that should never be treated as title/heading/body: watermarks, venue
# lines, license footers, URLs, DOIs, running page numbers.
NOISE_RE = re.compile(
    r"arxiv|Provided proper attribution|Proceedings of the|Conference on|"
    r"International (Conference|Workshop|Symposium)|http[s]?://|www\.|"
    r"©|copyright|DOI[:\s]|doi[:\s]|preprint submitted|Accepted to|"
    r"Published as|All rights reserved", re.IGNORECASE
)

PAGENO_RE = re.compile(r"^\s*\d{1,4}\s*$|^\s*Page\s+\d+\s+of\s+\d+\s*$", re.IGNORECASE)

# Concatenated section number + heading ("1Introduction", "3.2Attention")
NUMBERED_HEADING_RE = re.compile(
    r"^\s*(\d+(?:\.\d+)*)[\.\)]?\s*([A-Z\u00C0-\u024F\u4e00-\u9fff][^\n]{0,120})$"
)
ROMAN_HEADING_RE = re.compile(r"^\s*([IVX]{1,8})[\.\)]\s+(.+)$")
CHAPTER_HEADING_RE = re.compile(r"^\s*(第[一二三四五六七八九十百\d]+[章节部分])\s*[:：]?\s*(.*)$")


def heading_probe(text):
    """Collapse IEEE-style letter-spaced small caps for heading recognition."""
    return re.sub(r"\b([A-Z])\s+(?=[A-Z])", r"\1", text.strip())


def norm(s: str) -> str:
    """Normalize whitespace and unify common Unicode confusables, keep the text."""
    if not s:
        return ""
    s = unicodedata.normalize("NFC", s)
    s = s.replace("\u00ad", "")          # soft hyphen
    s = s.replace("\u200b", "")          # zero-width space
    s = s.replace("\ufb01", "fi").replace("\ufb02", "fl")  # ligatures
    s = re.sub(r"[ \t]+", " ", s)
    return s.strip()


def _is_cjk(ch: str) -> bool:
    return bool(ch) and ("\u4e00" <= ch <= "\u9fff" or "\u3400" <= ch <= "\u4dbf")


def _join_spans(spans, fallback_bbox):
    """Join spans on one PDF line without losing inter-word whitespace.

    PDF producers frequently split a line at every font/style change. Joining the
    span strings blindly turns ``or convolutional`` into ``orconvolutional``.
    We retain every character and insert a space only when the geometry shows a
    visible horizontal gap at a Latin-letter boundary.
    """
    parts = []
    prev = None
    for sp in spans:
        txt = sp.get("text", "")
        if not txt:
            continue
        if prev is not None:
            prev_txt = prev.get("text", "")
            pb = list(prev.get("bbox", fallback_bbox))
            cb = list(sp.get("bbox", fallback_bbox))
            gap = cb[0] - pb[2]
            size = max(float(sp.get("size", 10.0)), 1.0)
            need_space = (
                gap > max(0.45, 0.035 * size)
                and not prev_txt.endswith((" ", "\n", "-", "−"))
                and not txt.startswith((" ", "\n", ")", "]", "}", ",", ".", ";", ":", "，", "。", "）"))
                and not (_is_cjk(prev_txt[-1:]) or _is_cjk(txt[:1]))
            )
            if need_space:
                parts.append(" ")
        parts.append(txt)
        prev = sp
    return "".join(parts)


def _join_lines(lines):
    """Reflow lines inside one layout block; never merge distinct blocks."""
    texts = [ln.get("text", "") for ln in lines if ln.get("text", "")]
    if not texts:
        return ""
    out = texts[0]
    for nxt in texts[1:]:
        if not out:
            out = nxt
            continue
        # Join an end-of-line hyphenated Latin word, but retain a visible hyphen
        # when the next line starts with punctuation/uppercase (often a compound).
        if out.endswith("-") and nxt[:1].islower():
            out = out[:-1] + nxt
        elif _is_cjk(out[-1:]) or _is_cjk(nxt[:1]):
            out += nxt
        else:
            out += " " + nxt
    return out


def _split_authors(text):
    """Split comma-separated author lines and drop IEEE membership titles."""
    cleaned = re.sub(r"\s*[∗*†‡]+", "", text).strip(" ,;，；")
    if not cleaned:
        return []
    parts = [p.strip() for p in re.split(r"[,，、]|\s+and\s+", cleaned) if p.strip()]
    out = []
    for part in parts:
        if re.fullmatch(r"(?i)(Senior\s+Member|Member|Fellow|IEEE|IEEE\s+Member)", part):
            continue
        western = re.fullmatch(r"[A-ZÀ-ž][\wÀ-ž'.-]*(?:\s+[A-ZÀ-ž][\wÀ-ž'.-]*){1,3}", part)
        chinese = re.fullmatch(r"[\u4e00-\u9fff·]{2,4}", part)
        if western or chinese:
            out.append(part)
    return out or ([cleaned] if len(parts) == 1 else [])


def bbox_area(b):
    if not b or len(b) < 4:
        return 0.0
    return max(0.0, (b[2] - b[0])) * max(0.0, (b[3] - b[1]))


def bbox_center_x(b):
    return (b[0] + b[2]) / 2.0


def _union(a, b):
    return [min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3])]


def _iou(a, b):
    ix0, iy0 = max(a[0], b[0]), max(a[1], b[1])
    ix1, iy1 = min(a[2], b[2]), min(a[3], b[3])
    inter = max(0.0, ix1 - ix0) * max(0.0, iy1 - iy0)
    union = bbox_area(a) + bbox_area(b) - inter
    return inter / union if union > 0 else 0.0


def _split_references(text):
    """Split a merged reference block on [n] / [n-m] markers, keeping markers."""
    parts = re.split(r"(?=\[\d+\])", text)
    out = []
    for p in parts:
        p = p.strip()
        if not p:
            continue
        # split consecutive references glued together: "...2017.[96] ..."
        sub = re.split(r"(?=\.\[\d+\])", p)
        if len(sub) > 1:
            out.extend([s.strip() for s in sub if s.strip()])
        else:
            out.append(p)
    return out


def _split_footnote_text(text):
    """Split multiple marked notes that share one layout block."""
    if len(re.findall(r"[∗†‡]", text)) + len(re.findall(r"\*\s*[A-Z]", text)) < 2:
        return [text]
    parts = [p.strip() for p in re.split(r"(?=[∗†‡])|(?=\*\s*[A-Z])", text) if p.strip()]
    return parts if len(parts) > 1 and all(len(p) >= 8 for p in parts) else [text]


def is_math_heavy(text: str) -> bool:
    t = "".join(ch for ch in text if not ch.isspace())
    if not t:
        return False
    hits = sum(1 for ch in t if ch in MATH_CHARS or ch in "=+-*/^_"
               or "MATHEMATICAL" in unicodedata.name(ch, ""))
    return hits / len(t) >= 0.10 and len(t) >= 4


def _looks_like_formula(text: str) -> bool:
    """Heuristic for display-equation fragments (short, symbol-dense or (n)-numbered)."""
    t = text.strip()
    if not t:
        return False
    compact = "".join(ch for ch in t if not ch.isspace())
    if compact and all(ch in MATH_CHARS or ch in "=+-*/^_()[]{}.,;:"
                       or "MATHEMATICAL" in unicodedata.name(ch, "") for ch in compact):
        return True
    if is_math_heavy(t):
        return True
    if len(t) >= 60:
        return False
    if re.search(r"\(\d+\)\s*$", t):
        return True
    if any(ch in t for ch in "=()∑∫√∂∇≤≥±×÷·"):
        # avoid "Title (Acronym)" headings
        if re.fullmatch(r"[A-Za-z][A-Za-z\s\-]*\([A-Za-z\s\-]{2,20}\)", t):
            return False
        return True
    return False


# ----------------------------------------------------------------------------
# Backend: PyMuPDF
# ----------------------------------------------------------------------------

def backend_pymupdf(path: str, logger):
    import fitz  # PyMuPDF

    doc = fitz.open(path)
    pages = []
    for pno in range(doc.page_count):
        page = doc[pno]
        pw, ph = page.rect.width, page.rect.height
        d = page.get_text("dict")
        blocks = []
        for bi, blk in enumerate(d.get("blocks", [])):
            typ = blk.get("type", 0)
            bbox = list(blk.get("bbox", (0, 0, 0, 0)))
            if typ == 1:  # image block
                blocks.append({
                    "id": f"p{pno + 1}b{bi}", "type": "image", "bbox": bbox,
                    "text": "", "lines": [], "role": "image", "font": "", "size": 0.0,
                    "flags": 0, "words": [], "page": pno + 1,
                })
                continue
            lines = []
            words = []
            size_weight = Counter()
            font_counter = Counter()
            for ln in blk.get("lines", []):
                spans = ln.get("spans", [])
                ltext = _join_spans(spans, bbox)
                for sp in spans:
                    txt = sp.get("text", "")
                    sz = sp.get("size", 0.0)
                    size_weight[round(sz, 1)] += len(txt)
                    font_counter[sp.get("font", "")] += len(txt)
                    flags = sp.get("flags", 0)
                    ob = list(sp.get("bbox", bbox))
                    for w in re.findall(r"\S+", txt):
                        # word bbox approximated from span bbox; adequate for provenance
                        words.append({"text": w, "bbox": ob, "size": sz, "flags": flags})
                lines.append({"text": ltext, "bbox": list(ln.get("bbox", bbox))})
            text = _join_lines(lines)
            # dominant size weighted by character count (robust to drop caps & sub/sup)
            size = size_weight.most_common(1)[0][0] if size_weight else 0.0
            blocks.append({
                "id": f"p{pno + 1}b{bi}", "type": "text", "bbox": bbox,
                "text": text, "lines": lines,
                "role": "text", "font": font_counter.most_common(1)[0][0] if font_counter else "",
                "size": size, "flags": 0, "words": words, "page": pno + 1,
            })
        pages.append({
            "page": pno + 1, "width": pw, "height": ph,
            "blocks": blocks, "char_count": sum(len(b["text"]) for b in blocks),
            "image_count": sum(1 for b in blocks if b["type"] == "image"),
            "tables_raw": _pymupdf_tables(page),
        })
    return {"backend": "pymupdf", "pages": pages}


def _pymupdf_tables(page):
    tabs = []
    try:
        finder = page.find_tables()
    except Exception:
        return tabs
    for t in getattr(finder, "tables", []):
        try:
            rows = t.extract()
            if rows and max((len(r) for r in rows), default=0) >= 2:
                tabs.append({"bbox": list(t.bbox), "rows": rows})
        except Exception:
            continue
    return tabs


def _supplemental_pdfplumber_tables(path):
    """Second, independent table pass for borderless tables missed by PyMuPDF."""
    found = defaultdict(list)
    try:
        import pdfplumber
        with pdfplumber.open(path) as pdf:
            for pno, page in enumerate(pdf.pages, 1):
                try:
                    for table in page.find_tables():
                        rows = table.extract()
                        if len(rows) >= 2 and max((len(r) for r in rows), default=0) >= 2:
                            found[pno].append({"bbox": list(table.bbox), "rows": rows})
                except Exception:
                    continue
    except Exception:
        pass
    return found


# ----------------------------------------------------------------------------
# Backend: pdfplumber
# ----------------------------------------------------------------------------

def backend_pdfplumber(path: str, logger):
    import pdfplumber

    pages = []
    with pdfplumber.open(path) as pdf:
        for pno, page in enumerate(pdf.pages):
            pw, ph = page.width, page.height
            words = []
            for w in page.extract_words(use_text_flow=False, extra_attrs=["size"]):
                words.append({
                    "text": w["text"], "bbox": [w["x0"], w["top"], w["x1"], w["bottom"]],
                    "size": w.get("size", 0.0), "flags": 0,
                })
            # group words into lines and blocks via simple vertical/horizontal clustering
            blocks = _words_to_blocks(words, pno, pw)
            tables_raw = []
            try:
                for t in page.extract_tables():
                    tables_raw.append({"bbox": None, "rows": t})
            except Exception:
                pass
            pages.append({
                "page": pno + 1, "width": pw, "height": ph,
                "blocks": blocks,
                "char_count": sum(len(b["text"]) for b in blocks),
                "image_count": len(page.images),
                "tables_raw": tables_raw,
            })
    return {"backend": "pdfplumber", "pages": pages}


def _words_to_blocks(words, pno, pw):
    if not words:
        return []
    words = sorted(words, key=lambda w: (round(w["bbox"][1], 1), w["bbox"][0]))
    lines = []
    cur = [words[0]]
    for w in words[1:]:
        if abs(w["bbox"][1] - cur[-1]["bbox"][1]) < 2.5 and (w["bbox"][0] - cur[-1]["bbox"][2]) < 12:
            cur.append(w)
        else:
            lines.append(cur)
            cur = [w]
    if cur:
        lines.append(cur)
    # group lines into blocks by vertical gap
    blocks = []
    for li, ln in enumerate(lines):
        ln.sort(key=lambda w: w["bbox"][0])
        ltext = " ".join(w["text"] for w in ln)
        lb = [min(w["bbox"][0] for w in ln), min(w["bbox"][1] for w in ln),
              max(w["bbox"][2] for w in ln), max(w["bbox"][3] for w in ln)]
        size = max((w["size"] for w in ln), default=0.0)
        blocks.append({"id": f"p{pno+1}b{len(blocks)}", "type": "text", "bbox": lb,
                       "text": ltext, "lines": [{"text": ltext, "bbox": lb}],
                       "role": "text", "font": "", "size": size, "flags": 0,
                       "words": ln, "page": pno + 1})
    return blocks


# ----------------------------------------------------------------------------
# Backend: pdftotext (poppler) via -bbox-layout
# ----------------------------------------------------------------------------

def backend_pdftotext(path: str, logger):
    try:
        out = subprocess.run(
            ["pdftotext", "-bbox-layout", "-enc", "UTF-8", path, "-"],
            capture_output=True, text=True, check=True, timeout=120,
        ).stdout
    except (OSError, subprocess.CalledProcessError, subprocess.TimeoutExpired) as e:
        logger(f"pdftotext failed: {e}")
        return {"backend": "pdftotext", "pages": [], "error": str(e)}

    pages = []
    page_re = re.compile(r"<page\b[^>]*width=\"([\d.]+)\"\s+height=\"([\d.]+)\"[^>]*>(.*?)</page>", re.S)
    block_re = re.compile(r"<block\b([^>]*)>(.*?)</block>", re.S)
    line_re = re.compile(r"<line\b([^>]*)>(.*?)</line>", re.S)
    word_re = re.compile(r"<word\b([^>]*)>([^<]*)</word>", re.S)
    attr_re = re.compile(r'([\w]+)="([\d.]+)"')

    def bbox_from(attrs):
        return [float(attrs.get("xMin", 0)), float(attrs.get("yMin", 0)),
                float(attrs.get("xMax", 0)), float(attrs.get("yMax", 0))]

    for pm in page_re.finditer(out):
        pw, ph = float(pm.group(1)), float(pm.group(2))
        pno = len(pages) + 1
        blocks = []
        for bm in block_re.finditer(pm.group(3)):
            raw_lines = []
            for lm in line_re.finditer(bm.group(2)):
                lb = bbox_from(dict(attr_re.findall(lm.group(1))))
                words = []
                for wm in word_re.finditer(lm.group(2)):
                    wa = dict(attr_re.findall(wm.group(1)))
                    wb = bbox_from(wa)
                    wtxt = html.unescape(wm.group(2))
                    words.append({"text": wtxt, "bbox": wb,
                                  "size": max(0.0, wb[3] - wb[1]), "flags": 0})
                if not words:
                    continue
                heights = sorted(w["size"] for w in words if w["size"] > 0)
                size = heights[len(heights) // 2] if heights else 0.0
                raw_lines.append({"text": " ".join(w["text"] for w in words),
                                  "bbox": lb, "words": words, "size": size})
            if not raw_lines:
                # Some poppler versions emit blocks without explicit line tags.
                raw = bm.group(2)
                words = []
                for wm in word_re.finditer(raw):
                    wb = bbox_from(dict(attr_re.findall(wm.group(1))))
                    words.append({"text": html.unescape(wm.group(2)), "bbox": wb,
                                  "size": max(0.0, wb[3] - wb[1]), "flags": 0})
                if words:
                    raw_lines = [{"text": " ".join(w["text"] for w in words),
                                  "bbox": bbox_from(dict(attr_re.findall(bm.group(1)))),
                                  "words": words, "size": 0.0}]

            # Merge adjacent lines only when font height and vertical rhythm agree.
            # This keeps title/author/heading lines distinct while restoring paragraphs.
            groups = []
            current = []
            for line in raw_lines:
                if current:
                    prev = current[-1]
                    gap = line["bbox"][1] - prev["bbox"][3]
                    same_size = (not line["size"] or not prev["size"]
                                 or abs(line["size"] - prev["size"]) <= max(0.8, 0.10 * max(line["size"], prev["size"])))
                    if not same_size or gap > max(4.0, 1.15 * max(line["size"], prev["size"])) or gap < -3:
                        groups.append(current)
                        current = []
                current.append(line)
            if current:
                groups.append(current)

            for group in groups:
                bbox = [min(x["bbox"][0] for x in group), min(x["bbox"][1] for x in group),
                        max(x["bbox"][2] for x in group), max(x["bbox"][3] for x in group)]
                words = [w for line in group for w in line["words"]]
                sizes = sorted(w["size"] for w in words if w["size"] > 0)
                size = sizes[len(sizes) // 2] if sizes else 0.0
                lines = [{"text": x["text"], "bbox": x["bbox"], "words": x["words"]} for x in group]
                blocks.append({"id": f"p{pno}b{len(blocks)}", "type": "text", "bbox": bbox,
                               "text": _join_lines(lines), "lines": lines,
                               "role": "text", "font": "", "size": size, "flags": 0,
                               "words": words, "page": pno})
        pages.append({"page": pno, "width": pw, "height": ph, "blocks": blocks,
                      "char_count": sum(len(b["text"]) for b in blocks),
                      "image_count": 0, "tables_raw": []})
    return {"backend": "pdftotext", "pages": pages}


# ----------------------------------------------------------------------------
# Reading order
# ----------------------------------------------------------------------------

def is_full_width(block, page_w):
    w = block["bbox"][2] - block["bbox"][0]
    return w > 0.55 * page_w and w > 40


def detect_columns(blocks, page_w):
    mid = page_w / 2.0
    cols = [b for b in blocks if b["type"] == "text" and not is_full_width(b, page_w) and b["text"].strip()]
    if len(cols) < 6:
        return 1
    left = [b for b in cols if bbox_center_x(b["bbox"]) < mid]
    right = [b for b in cols if bbox_center_x(b["bbox"]) >= mid]
    if len(left) < 3 or len(right) < 3:
        return 1
    # Use medians rather than extrema: a single long formula/caption must not
    # make a valid two-column page look single-column.
    lc = sorted(bbox_center_x(b["bbox"]) for b in left)
    rc = sorted(bbox_center_x(b["bbox"]) for b in right)
    lright = sorted(b["bbox"][2] for b in left)[len(left) // 2]
    rleft = sorted(b["bbox"][0] for b in right)[len(right) // 2]
    center_separation = rc[len(rc) // 2] - lc[len(lc) // 2]
    if center_separation > 0.16 * page_w and rleft - lright > -0.025 * page_w:
        return 2
    return 1


def order_page_blocks(blocks, page_w, page_h):
    """Return blocks sorted in document reading order."""
    if not blocks:
        return blocks
    ncol = detect_columns(blocks, page_w)
    if ncol == 1:
        return sorted(blocks, key=lambda b: (round(b["bbox"][1], 1), b["bbox"][0]))

    mid = page_w / 2.0
    full = [b for b in blocks if is_full_width(b, page_w)]
    left = [b for b in blocks if not is_full_width(b, page_w) and bbox_center_x(b["bbox"]) < mid]
    right = [b for b in blocks if not is_full_width(b, page_w) and bbox_center_x(b["bbox"]) >= mid]
    full.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
    left.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
    right.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))

    out = []
    li = ri = 0
    for f in full:
        fy = f["bbox"][1]
        while li < len(left) and left[li]["bbox"][1] < fy:
            out.append(left[li]); li += 1
        while ri < len(right) and right[ri]["bbox"][1] < fy:
            out.append(right[ri]); ri += 1
        out.append(f)
    while li < len(left):
        out.append(left[li]); li += 1
    while ri < len(right):
        out.append(right[ri]); ri += 1
    return out


# ----------------------------------------------------------------------------
# Classification & structure
# ----------------------------------------------------------------------------

def classify_role(block, body_size, page_w, page_h):
    text = block["text"].strip()
    if not text:
        return "image" if block["type"] == "image" else "empty"
    x0, y0, x1, y1 = block["bbox"]
    w, h = x1 - x0, y1 - y0
    size = block.get("size", 0.0)

    # Bibliographic entries at the bottom of a page are content, not page chrome.
    if REF_MARK_RE.match(text) and len(text) < 900:
        return "reference"
    # Page chrome: position alone is insufficient (otherwise the last body line
    # on a page is discarded). Require a page number/noise signature or small type.
    if ((y1 < page_h * 0.06 or y0 > page_h * 0.94)
            and (PAGENO_RE.match(text) or NOISE_RE.search(text)
                 or (0 < size < body_size * 0.90))):
        return "header_footer"
    if PAGENO_RE.match(text) and (y1 < page_h * 0.12 or y0 > page_h * 0.88):
        return "header_footer"
    if NOISE_RE.search(text) and (y1 < page_h * 0.15 or y0 > page_h * 0.85):
        return "header_footer"
    # vertical / margin watermarks (e.g. arXiv stamp on the left edge)
    if NOISE_RE.search(text) and (x1 < page_w * 0.08 or x0 > page_w * 0.92):
        return "header_footer"
    # Author notes, funding notes and footnotes are usually small text near the
    # bottom. Keep them separately instead of discarding them as page chrome.
    if (y0 > page_h * 0.70 and len(text) < 900
            and (re.match(r"^\s*(?:[∗*†‡]|Equal contribution|Listing order)", text, re.I)
                 or (y0 > page_h * 0.76 and 0 < size < body_size * 0.93))
            and not PAGENO_RE.match(text)):
        return "footnote"

    if CAPTION_RE.match(text):
        return "caption"
    if w < page_w * 0.45 and _looks_like_formula(text):
        return "equation"
    if is_heading(text, size, body_size, page_w):
        return "heading"
    if REF_MARK_RE.match(text) and len(text) < 600:
        return "reference"
    return "body"


def is_heading(text, size, body_size, page_w):
    if NOISE_RE.search(text):
        return False
    if any("MATHEMATICAL" in unicodedata.name(ch, "") for ch in text):
        return False
    if len(text) > 140:
        return False
    # numbered headings (with or without a space after the number)
    m = NUMBERED_HEADING_RE.match(text)
    if m or ROMAN_HEADING_RE.match(text) or CHAPTER_HEADING_RE.match(text):
        return True
    # named / unnumbered headings: Abstract, Introduction, References, ...
    probe = heading_probe(text)
    named = re.match(r"^\s*(Abstract|Keywords|Index Terms|Introduction|Background|Methodology|Methods|"
                     r"Experiments?|Results?|Discussion|Conclusion|Conclusions|References|"
                     r"Bibliography|Appendix|Acknowledg|Acknowledgment|Acknowledgements|"
                     r"Related Work|摘要|关键词|引言|绪论|方法|结果|讨论|结论|参考文献|致谢|附录|相关工作)\b",
                     probe, re.IGNORECASE)
    if named:
        label = named.group(1).lower()
        if label in ("abstract", "摘要", "keywords", "keyword", "index terms", "关键词"):
            return True
        # Do not turn "Acknowledgements We are grateful ..." into a heading.
        return len(text) <= 100 and len(probe.split()) <= 14
    # Larger-font fallback: require a genuine multi-word title or Chinese title.
    # This rejects one-word axis labels and mathematical figure annotations.
    if size > body_size * 1.18 and len(text.split()) <= 12 and not text.endswith((".", "。", ",", "，")):
        if len(text.strip()) < 3 or _looks_like_formula(text):
            return False
        words = text.split()
        has_cjk = any(_is_cjk(ch) for ch in text)
        alpha_words = [w for w in words if re.search(r"[A-Za-z]", w)]
        stopwords = {"a", "an", "the", "on", "of", "and", "or", "in", "for", "with",
                     "to", "by", "from", "using", "via", "at", "as", "&"}
        significant = [w for w in alpha_words if w.lower().strip(",:;()[]") not in stopwords]
        title_shaped = (len(words) >= 2 and len(alpha_words) >= 2 and bool(significant)
                        and all(re.match(r"^[^A-Za-z]*[A-Z]", w) for w in significant))
        if re.search(r"Member|Fellow|IEEE|University|Institute|@|大学|学院|研究院", text, re.I):
            title_shaped = False
        return (has_cjk and len(text) <= 45) or title_shaped
    return False


def estimate_body_size(blocks):
    sizes = [b.get("size", 0.0) for b in blocks if b["type"] == "text" and b["text"].strip() and 0 < b.get("size", 0) < 100]
    if not sizes:
        return 10.0
    return sorted(sizes)[len(sizes) // 2]


def section_level(number: str) -> int:
    if not number:
        return 1
    if re.fullmatch(r"\d+", number):
        return 1
    if re.fullmatch(r"\d+(\.\d+)+", number):
        return number.count(".") + 1
    if re.fullmatch(r"[IVX]+", number):
        return 1
    return 1


def sequence_filter_sections(sections, blocks):
    """Reject numeric table/list rows that merely look like section headings."""
    sequenced = []
    arabic_top = None
    roman_mode = False
    demoted_orders = set()
    for s in sections:
        number = s.get("number") or ""
        valid = True
        if re.fullmatch(r"\d+(?:\.\d+)*", number):
            parts = [int(x) for x in number.split(".")]
            if len(parts) == 1:
                value = parts[0]
                if value < 1 or value > 40 or (roman_mode and arabic_top is None):
                    valid = False
                elif arabic_top is None and value != 1:
                    valid = False
                elif arabic_top is not None and value != arabic_top + 1:
                    valid = False
                if valid:
                    arabic_top = value
                    roman_mode = False
            else:
                if (len(parts) > 4 or parts[0] < 1 or parts[0] > 40
                        or parts[-1] < 1 or parts[-1] > 60
                        or arabic_top is None or parts[0] != arabic_top):
                    valid = False
        elif re.fullmatch(r"[IVX]+", number):
            roman_mode = True
            arabic_top = None
        if valid:
            sequenced.append(s)
        else:
            demoted_orders.add(s.get("start_block"))
    for b in blocks:
        if b.get("order") in demoted_orders and b.get("role") == "heading":
            b["role"] = "equation" if _looks_like_formula(b["text"]) else "body"
    return sequenced


# ----------------------------------------------------------------------------
# OCR
# ----------------------------------------------------------------------------

_OCR_LANG_CACHE = None


def _select_ocr_lang(requested):
    """Choose only languages actually installed in the runtime image."""
    global _OCR_LANG_CACHE
    if _OCR_LANG_CACHE is None:
        try:
            res = subprocess.run(["tesseract", "--list-langs"], capture_output=True,
                                 text=True, timeout=10)
            _OCR_LANG_CACHE = set(res.stdout.splitlines()[1:])
        except Exception:
            _OCR_LANG_CACHE = set()
    available = _OCR_LANG_CACHE
    wanted = [x for x in re.split(r"[+,]", requested or "eng") if x]
    selected = [x for x in wanted if x in available]
    if selected:
        return "+".join(selected), None
    if "eng" in available:
        return "eng", f"requested OCR languages unavailable: {requested}; used eng"
    choices = sorted(available - {"osd"})
    if choices:
        return choices[0], f"requested OCR languages unavailable: {requested}; used {choices[0]}"
    return None, "no tesseract language data installed"


def ocr_page(pno, path, lang, logger):
    """Render one page and OCR it with tesseract if available. Returns text."""
    if not shutil_which("tesseract"):
        return None, "tesseract not available"
    if not shutil_which("pdftoppm"):
        return None, "pdftoppm not available"
    selected_lang, lang_warning = _select_ocr_lang(lang)
    if not selected_lang:
        return None, lang_warning
    if lang_warning:
        logger(lang_warning)
    import tempfile, os
    with tempfile.TemporaryDirectory() as td:
        prefix = os.path.join(td, "page")
        png = prefix + ".png"
        try:
            subprocess.run(
                ["pdftoppm", "-f", str(pno), "-l", str(pno), "-singlefile",
                 "-r", "220", "-gray", "-png", path, prefix],
                check=True, capture_output=True, timeout=45,
            )
            if not os.path.exists(png):
                return None, "render failed"
            res = subprocess.run(
                ["tesseract", png, "stdout", "-l", selected_lang, "--psm", "1"],
                capture_output=True, text=True, timeout=60,
            )
            if res.returncode != 0:
                return None, f"tesseract rc={res.returncode}: {res.stderr[-300:]}"
            if not res.stdout.strip():
                return None, "OCR returned empty text"
            warning = f"; {lang_warning}" if lang_warning else ""
            return res.stdout, (f"OCR completed with {selected_lang}{warning}")
        except subprocess.TimeoutExpired:
            return None, "OCR/render timeout"
        except Exception as e:
            return None, f"ocr error: {e}"


def shutil_which(name):
    import shutil
    return shutil.which(name)


def _overlap_1d(a0, a1, b0, b1):
    return max(0.0, min(a1, b1) - max(a0, b0))


def merge_equation_fragments(equations):
    """Merge overlapping numerator/denominator/script fragments of one display.

    The rule is deliberately conservative: a strong vertical *and* horizontal
    overlap is required, and two separately numbered equations are never merged.
    Original fragment text and boxes are retained for auditability.
    """
    if not equations:
        return []
    ordered = sorted(equations, key=lambda e: (e["page"], e["bbox"][1], e["bbox"][0]))
    merged = []
    for eq in ordered:
        if not merged:
            merged.append(dict(eq, fragments=[{"id": eq["id"], "text": eq.get("unicode", ""),
                                                "bbox": eq["bbox"]}]))
            continue
        prev = merged[-1]
        a, b = prev["bbox"], eq["bbox"]
        same_page = prev["page"] == eq["page"]
        v_overlap = _overlap_1d(a[1], a[3], b[1], b[3])
        min_h = max(1.0, min(a[3] - a[1], b[3] - b[1]))
        h_overlap = _overlap_1d(a[0], a[2], b[0], b[2])
        min_w = max(1.0, min(a[2] - a[0], b[2] - b[0]))
        numbered_both = prev.get("number") is not None and eq.get("number") is not None
        can_merge = (same_page and not numbered_both and v_overlap / min_h >= 0.25
                     and h_overlap / min_w >= 0.20)
        if can_merge:
            prev["bbox"] = _union(a, b)
            prev["unicode"] = (prev.get("unicode", "") + " " + eq.get("unicode", "")).strip()
            prev["number"] = eq.get("number") or prev.get("number")
            prev["subsup"] = (prev.get("subsup") or []) + (eq.get("subsup") or [])
            prev.setdefault("fragments", []).append({"id": eq["id"], "text": eq.get("unicode", ""),
                                                      "bbox": eq["bbox"]})
            prev["merge_method"] = "baseline_overlap"
        else:
            merged.append(dict(eq, fragments=[{"id": eq["id"], "text": eq.get("unicode", ""),
                                                "bbox": eq["bbox"]}]))
    return merged


def build_paragraphs(blocks):
    """Build body paragraphs and join only evidence-backed cross-page continuations."""
    body = [b for b in blocks if b.get("role") == "body" and b.get("type") in ("text", "ocr")]
    body.sort(key=lambda b: b.get("order", 0))
    paragraphs = []
    for block in body:
        text = block.get("text", "").strip()
        if not text:
            continue
        if paragraphs:
            prev = paragraphs[-1]
            prev_text = prev["text"].rstrip()
            terminal = prev_text.endswith((".", "。", "!", "?", "！", "？", ";", "；", ":", "："))
            lowercase_next = bool(re.match(r"^[a-z]", text))
            cjk_next = _is_cjk(text[:1])
            hyphenated = prev_text.endswith("-") and lowercase_next
            adjacent_page = block["page"] == prev["end_page"] + 1
            if adjacent_page and (hyphenated or (not terminal and (lowercase_next or cjk_next))):
                if hyphenated:
                    prev["text"] = prev_text[:-1] + text
                else:
                    prev["text"] = _join_lines([{"text": prev_text}, {"text": text}])
                prev["end_page"] = block["page"]
                prev["pages"].append(block["page"])
                prev["bboxes"].append(block["bbox"])
                prev["block_ids"].append(block["id"])
                prev["continued"] = True
                continue
        paragraphs.append({
            "id": f"para{len(paragraphs)+1}", "page": block["page"], "end_page": block["page"],
            "pages": [block["page"]], "bbox": block["bbox"], "bboxes": [block["bbox"]],
            "block_ids": [block["id"]], "text": text, "continued": False,
        })
    return paragraphs


# ----------------------------------------------------------------------------
# Table helpers
# ----------------------------------------------------------------------------

def rows_to_markdown(rows):
    if not rows:
        return ""
    rows = [[("" if c is None else str(c)).replace("\n", " ") for c in r] for r in rows]
    ncol = max(len(r) for r in rows)
    rows = [r + [""] * (ncol - len(r)) for r in rows]
    out = ["| " + " | ".join(rows[0]) + " |", "| " + " | ".join(["---"] * ncol) + " |"]
    for r in rows[1:]:
        out.append("| " + " | ".join(r) + " |")
    return "\n".join(out)


def rows_to_html(rows):
    if not rows:
        return ""
    ncol = max(len(r) for r in rows)
    rows = [r + [""] * (ncol - len(r)) for r in rows]
    out = ["<table>", "<thead><tr>"]
    for c in rows[0]:
        out.append(f"<th>{html.escape('' if c is None else str(c))}</th>")
    out.append("</tr></thead><tbody>")
    for r in rows[1:]:
        out.append("<tr>")
        for c in r:
            out.append(f"<td>{html.escape('' if c is None else str(c))}</td>")
        out.append("</tr>")
    out.append("</tbody></table>")
    return "".join(out)


def compute_col_row_spans(rows):
    """Flag possible merged cells; empty-cell evidence is explicitly heuristic."""
    spans = []
    if not rows:
        return spans
    ncol = max(len(r) for r in rows)
    grid = [list(r) + [""] * (ncol - len(r)) for r in rows]
    for ri, row in enumerate(grid):
        for ci, cell in enumerate(row):
            value = (cell or "").strip()
            if not value:
                continue
            horizontal = 0
            for cj in range(ci + 1, ncol):
                if (row[cj] or "").strip():
                    break
                horizontal += 1
            if horizontal:
                spans.append({"type": "colspan", "row": ri, "col": ci,
                              "span": horizontal + 1, "value": value,
                              "confidence": "low", "evidence": "following empty cells"})
            if ri + 1 < len(grid):
                vertical = 0
                for rj in range(ri + 1, len(grid)):
                    if (grid[rj][ci] or "").strip():
                        break
                    # A completely empty row is not evidence for a merged cell.
                    if not any((x or "").strip() for x in grid[rj]):
                        break
                    vertical += 1
                if vertical:
                    spans.append({"type": "rowspan", "row": ri, "col": ci,
                                  "span": vertical + 1, "value": value,
                                  "confidence": "low", "evidence": "empty cells below"})
    return spans


def estimate_header_rows(rows):
    if len(rows) < 3:
        return 1 if rows else 0
    first_empty = any(not (c or "").strip() for c in rows[0])
    second = " ".join((c or "") for c in rows[1])
    second_is_numeric = bool(second) and len(re.findall(r"\d", second)) >= max(2, len(second) * 0.25)
    return 2 if first_empty and not second_is_numeric else 1


def merge_cross_page_tables(tables):
    """Merge only explicit continued tables (续表/continued), never by page proximity alone."""
    if not tables:
        return []
    merged = []
    for table in sorted(tables, key=lambda t: (t["page"], (t.get("bbox") or [0, 0])[1])):
        caption = table.get("caption") or ""
        continued = bool(re.search(r"续\s*表|continued|cont(?:inue)?d\.?\b", caption, re.I))
        if continued and merged:
            prev = merged[-1]
            same_columns = len(prev.get("rows", [[]])[0]) == len(table.get("rows", [[]])[0])
            consecutive = table["page"] <= max(prev.get("pages", [prev["page"]])) + 1
            if same_columns and consecutive:
                rows = table.get("rows") or []
                if rows and prev.get("rows") and rows[0] == prev["rows"][0]:
                    rows = rows[1:]  # repeated header on continuation page
                prev["rows"] = prev.get("rows", []) + rows
                prev["markdown"] = rows_to_markdown(prev["rows"])
                prev["html"] = rows_to_html(prev["rows"])
                prev["spans"] = compute_col_row_spans(prev["rows"])
                prev.setdefault("pages", [prev["page"]]).append(table["page"])
                prev.setdefault("page_bboxes", {str(prev["page"]): prev.get("bbox")})[str(table["page"])] = table.get("bbox")
                prev["continued"] = True
                prev.setdefault("continued_captions", []).append(caption)
                continue
        table.setdefault("pages", [table["page"]])
        table["header_rows"] = estimate_header_rows(table.get("rows") or [])
        merged.append(table)
    return merged


# ----------------------------------------------------------------------------
# Main parse
# ----------------------------------------------------------------------------

def parse(path: str, lang: str = "eng", use_ocr: bool = True, logger=print):
    result = {
        "schema": "scientific-pdf-parse/1.1",
        "source": {"path": path},
        "metadata": {},
        "reading_order": [],
        "blocks": [],
        "sections": [],
        "tables": [],
        "figures": [],
        "equations": [],
        "footnotes": [],
        "references": [],
        "headers_footers": [],
        "scanned": {"pages": [], "ocr_used": False},
        "uncertainty": [],
        "stats": {},
    }

    data = {"backend": "none", "pages": []}
    backend_errors = []
    for backend in (backend_pymupdf, backend_pdfplumber, backend_pdftotext):
        try:
            candidate = backend(path, logger)
            if candidate.get("error"):
                backend_errors.append(f"{backend.__name__}: {candidate['error']}")
            if candidate.get("pages"):
                data = candidate
                break
        except Exception as exc:
            # Missing optional packages, encryption, damaged xref tables and
            # malformed fonts must degrade to the next backend, never crash the run.
            backend_errors.append(f"{backend.__name__}: {type(exc).__name__}: {exc}")
            logger(backend_errors[-1])
    result["source"]["backend"] = data.get("backend", "none")
    if backend_errors:
        result["source"]["backend_errors"] = backend_errors
        result["uncertainty"].append({
            "item": "backend", "issue": "; ".join(backend_errors),
            "level": "high" if not data.get("pages") else "medium",
        })

    pages = data.get("pages", [])
    all_blocks = []
    for pg in pages:
        all_blocks.extend(pg["blocks"])
    body_size = estimate_body_size(all_blocks)

    # --- header/footer detection: repeated text near top/bottom ---
    hf_counter = Counter()
    for pg in pages:
        for b in pg["blocks"]:
            t = norm(b["text"])
            if not t:
                continue
            y0, y1 = b["bbox"][1], b["bbox"][3]
            if y1 < pg["height"] * 0.07 or y0 > pg["height"] * 0.93:
                hf_counter[(t[:60], round(y0))] += 1
    repeated_hf = {k for k, c in hf_counter.items() if c >= 2}

    global_block_id = 0
    for pg in pages:
        ordered = order_page_blocks(pg["blocks"], pg["width"], pg["height"])
        for b in ordered:
            global_block_id += 1
            b["global_id"] = global_block_id
            b["order"] = len(result["reading_order"])
            t = norm(b["text"])
            # header/footer override
            y0, y1 = b["bbox"][1], b["bbox"][3]
            hf_key = (t[:60], round(y0)) if t else ("", -1)
            is_hf = hf_key in repeated_hf
            role = "header_footer" if (is_hf and b["type"] == "text") else classify_role(
                b, body_size, pg["width"], pg["height"])
            b["role"] = role
            b["text_norm"] = t
            result["reading_order"].append(b["id"])
            result["blocks"].append({
                "id": b["id"], "page": b["page"], "bbox": b["bbox"], "type": b["type"],
                "role": role, "text": t, "font": b.get("font", ""),
                "size": round(b.get("size", 2.0), 2), "flags": b.get("flags", 0),
                "order": b["order"],
            })
            if role == "header_footer":
                result["headers_footers"].append({"id": b["id"], "page": b["page"], "bbox": b["bbox"], "text": t})
            elif role == "equation":
                em = re.search(r"[（(]\s*([A-Za-z]?\d+(?:[.\-]\d+)*)\s*[）)]\s*$", t)
                result["equations"].append({
                    "id": b["id"], "page": b["page"], "bbox": b["bbox"],
                    "number": em.group(1) if em else None,
                    "unicode": t, "latex_hint": None,
                    "subsup": _subsup_hints(b), "confidence": "medium",
                })
            elif role == "footnote":
                for note_text in _split_footnote_text(t):
                    result["footnotes"].append({
                        "id": f"{b['id']}f{len(result['footnotes'])+1}",
                        "page": b["page"], "bbox": b["bbox"], "text": note_text,
                        "block_id": b["id"],
                    })
            elif role == "reference":
                result["references"].append({"id": b["id"], "page": b["page"], "bbox": b["bbox"], "text": t})

    # --- scanned-page detection + OCR ---
    for pg in pages:
        if pg["char_count"] < 40:
            result["scanned"]["pages"].append(pg["page"])
    if result["scanned"]["pages"] and use_ocr:
        for pno in result["scanned"]["pages"]:
            txt, err = ocr_page(pno, path, lang, logger)
            if txt is not None:
                result["scanned"]["ocr_used"] = True
                # OCR has page-level provenance but no reliable word boxes.
                ocr_block = {
                    "id": f"ocr-p{pno}", "page": pno,
                    "bbox": [0, 0, pages[pno - 1].get("width", 0), pages[pno - 1].get("height", 0)],
                    "type": "ocr", "role": "body", "text": norm(txt),
                    "font": "", "size": 0, "flags": 0, "order": len(result["blocks"]),
                }
                result["blocks"].append(ocr_block)
                result["reading_order"].append(ocr_block["id"])
                if err:
                    result["uncertainty"].append({
                        "item": f"page {pno}", "issue": err, "level": "low",
                    })
            else:
                result["uncertainty"].append({
                    "item": f"page {pno}", "issue": err, "level": "high",
                    "evidence": "no text layer and OCR unavailable",
                })

    # --- post-pass: extend header/footer to short continuation fragments ---
    for i, b in enumerate(result["blocks"]):
        if b["role"] != "body" or b["type"] != "text":
            continue
        prev = None
        for j in range(i - 1, -1, -1):
            if result["blocks"][j]["page"] == b["page"]:
                prev = result["blocks"][j]
                break
        if prev is not None and prev["role"] == "header_footer":
            gap = b["bbox"][1] - prev["bbox"][3]
            chrome_like = (bool(NOISE_RE.search(b["text"])) or bool(PAGENO_RE.match(b["text"]))
                           or b.get("size", 0) <= body_size * 1.05)
            if -2 <= gap < 30 and len(b["text"]) < 120 and chrome_like:
                b["role"] = "header_footer"
                result["headers_footers"].append(
                    {"id": b["id"], "page": b["page"], "bbox": b["bbox"], "text": b["text"]})

    # --- sections ---
    sections = []
    current = None
    for blk in result["blocks"]:
        if blk["role"] == "heading":
            text = blk["text"]
            number = None
            heading = text
            m = NUMBERED_HEADING_RE.match(text)
            rm = ROMAN_HEADING_RE.match(text)
            cm = CHAPTER_HEADING_RE.match(text)
            if m:
                number = m.group(1)
                heading = (m.group(2) or "").strip() or text
            elif rm:
                number = rm.group(1)
                heading = heading_probe(rm.group(2).strip())
            elif cm:
                number = cm.group(1)
                heading = cm.group(2).strip() or cm.group(1)
            else:
                nm = re.match(r"^\s*(Abstract|Keywords|Index Terms|Introduction|Background|Methodology|"
                              r"Methods|Experiments?|Results?|Discussion|Conclusion|Conclusions|"
                              r"References|Bibliography|Appendix|Acknowledgments?|"
                              r"Related Work|摘要|关键词|引言|绪论|方法|结果|讨论|结论|参考文献|致谢|附录|相关工作)\b",
                              heading_probe(text), re.IGNORECASE)
                if nm:
                    heading = nm.group(1)
                    number = ""
            level = section_level(number) if number else 1
            current = {
                "id": f"sec{len(sections)+1}", "level": level, "number": number,
                "heading": heading, "raw": text, "page": blk["page"], "bbox": blk["bbox"],
                "start_block": blk["order"], "end_block": None,
            }
            sections.append(current)
        elif current is not None and blk["role"] in ("body", "caption", "equation"):
            current["end_block"] = blk["order"]
    for s in sections:
        if s["end_block"] is None:
            s["end_block"] = s["start_block"]
    sections = sequence_filter_sections(sections, result["blocks"])
    result["sections"] = sections

    # --- references: split the References/Bibliography section at [n] markers,
    # merging continuation lines and keeping page/bbox provenance ---
    ref_section = None
    for s in sections:
        if re.search(r"References|Bibliography|参考文献", s["heading"], re.I):
            ref_section = s
            break
    if ref_section is not None:
        start = ref_section["start_block"]
        # A bibliography ends at the next recognized section (typically an
        # appendix). False numeric/table headings were already filtered above.
        later = [x["start_block"] for x in sections if x["start_block"] > start]
        end = min(later) if later else len(result["blocks"])
        refs = []
        cur = None
        section_text = " ".join(b["text"] for b in result["blocks"]
                                if start < b["order"] < end and b["type"] in ("text", "ocr"))
        # Never mix marker grammars: decimals such as "arXiv 3. ACL" are not
        # new references in an otherwise [n]-numbered bibliography.
        bracket_style = len(re.findall(r"\[\d+\]", section_text)) >= 2
        marker = r"\[\d+\]" if bracket_style else r"\d{1,3}\.\s+(?=[A-Z\u00C0-\u024F\u4e00-\u9fff])"
        for blk in result["blocks"]:
            if not (start < blk["order"] < end and blk["type"] in ("text", "ocr")):
                continue
            if blk["role"] == "header_footer" and not re.match(rf"^{marker}", blk["text"].strip()):
                continue
            # Splitting is deliberately confined to the references section.
            for seg in re.split(rf"(?={marker})", blk["text"]):
                seg = seg.strip()
                if not seg:
                    continue
                if re.match(rf"^{marker}", seg):
                    if cur is not None:
                        refs.append(cur)
                    cur = {"id": f"ref{len(refs)+1}", "text": seg,
                           "page": blk["page"], "bbox": list(blk["bbox"]),
                           "block_id": blk["id"]}
                else:
                    if cur is not None:
                        # Do not absorb a short caption on the next page into a
                        # reference that already ended with a full sentence.
                        if (blk["page"] != cur["page"] and len(seg) < 100
                                and cur["text"].rstrip().endswith((".", "。", ".”"))):
                            continue
                        cur["text"] += " " + seg
                        if blk["page"] == cur["page"]:
                            cur["bbox"] = _union(cur["bbox"], blk["bbox"])
        if cur is not None:
            refs.append(cur)
        if refs:
            result["references"] = refs

    # Merge display-equation fragments before reporting formula counts.
    result["equations"] = merge_equation_fragments(result["equations"])

    # --- tables ---
    for pg in pages:
        for tr in pg.get("tables_raw", []):
            rows = tr.get("rows") or []
            clean = [[norm(c) if isinstance(c, str) else c for c in r] for r in rows]
            result["tables"].append({
                "id": f"tbl-p{pg['page']}-{len(result['tables'])+1}",
                "page": pg["page"], "bbox": tr.get("bbox"),
                "markdown": rows_to_markdown(clean),
                "html": rows_to_html(clean),
                "rows": clean,
                "spans": compute_col_row_spans(clean),
                "confidence": "medium",
            })

    # Independent pdfplumber pass: catches many borderless academic tables.
    if result["source"].get("backend") == "pymupdf":
        table_caption_pages = {b["page"] for b in result["blocks"]
                               if b["role"] == "caption" and re.match(r"^\s*(Table|Tab\.?|表)\s*[\dIVX]+", b["text"], re.I)}
        for pno, candidates in _supplemental_pdfplumber_tables(path).items():
            if pno not in table_caption_pages:
                continue
            for tr in candidates:
                tb = tr.get("bbox")
                duplicate = any(
                    t["page"] == pno and t.get("bbox") and tb and _iou(t["bbox"], tb) > 0.20
                    for t in result["tables"]
                )
                if duplicate:
                    continue
                clean = [[norm(c) if isinstance(c, str) else c for c in r]
                         for r in (tr.get("rows") or [])]
                result["tables"].append({
                    "id": f"tbl-p{pno}-{len(result['tables'])+1}",
                    "page": pno, "bbox": tb,
                    "markdown": rows_to_markdown(clean), "html": rows_to_html(clean),
                    "rows": clean, "spans": compute_col_row_spans(clean),
                    "confidence": "medium", "detector": "pdfplumber-supplemental",
                })

    # Attach a nearby Table/表 caption; retain the block for verification.
    table_captions = [b for b in result["blocks"]
                      if b["role"] == "caption" and re.match(r"^\s*(Table|Tab\.?|表)\s*[\dIVX]+", b["text"], re.I)]
    for table in result["tables"]:
        table["caption"] = None
        if not table.get("bbox"):
            continue
        candidates = [c for c in table_captions if c["page"] == table["page"]]
        if candidates:
            ty0, ty1 = table["bbox"][1], table["bbox"][3]
            best = min(candidates, key=lambda c: min(abs(c["bbox"][3] - ty0), abs(c["bbox"][1] - ty1)))
            distance = min(abs(best["bbox"][3] - ty0), abs(best["bbox"][1] - ty1))
            if distance < 180:
                table["caption"] = best["text"]
                table["caption_block_id"] = best["id"]

    result["tables"] = merge_cross_page_tables(result["tables"])

    # --- figures (image blocks) + captions ---
    MIN_FIG_AREA = 1500.0  # drop glyph-sized vector/bitmap fragments
    img_blocks = [b for b in result["blocks"]
                  if b["type"] == "image" and bbox_area(b["bbox"]) >= MIN_FIG_AREA]
    merged_figs = []
    for b in sorted(img_blocks, key=lambda x: (x["page"], x["bbox"][1], x["bbox"][0])):
        placed = False
        for g in merged_figs:
            if g["page"] == b["page"] and _iou(g["bbox"], b["bbox"]) > 0.1:
                g["bbox"] = _union(g["bbox"], b["bbox"])
                placed = True
                break
        if not placed:
            merged_figs.append({"id": b["id"], "page": b["page"], "bbox": list(b["bbox"]), "caption": None})
    result["figures"] = merged_figs
    # Attach only genuine figure captions, never a nearby Table/表 caption.
    captions = [b for b in result["blocks"] if b["role"] == "caption"
                and re.match(r"^\s*(Fig(ure)?\.?|图)\s*[\dIVX]+", b["text"], re.I)]
    for fig in result["figures"]:
        same_page = [c for c in captions if c["page"] == fig["page"]]
        best = min(same_page, key=lambda c: abs(c["bbox"][1] - fig["bbox"][3]), default=None) if same_page else None
        if best:
            distance = abs(best["bbox"][1] - fig["bbox"][3])
            if distance < 200:
                fig["caption"] = best["text"]
                fig["caption_block_id"] = best["id"]

    # --- metadata (heuristic, flagged as such) ---
    page1 = [b for b in result["blocks"] if b["page"] == 1 and b["role"] not in ("header_footer",)]
    text_blocks_p1 = [b for b in page1 if b["type"] == "text" and b["text"].strip()]
    title_candidates = [
        b for b in text_blocks_p1
        if not NOISE_RE.search(b["text"]) and not b["text"].lstrip().startswith("arXiv")
    ]
    if title_candidates:
        # title = largest font in the TOP third of page 1 (above authors/abstract/body),
        # merging adjacent lines rendered at the same large size.
        p1_h = pages[0]["height"] if pages else 800
        top_candidates = [b for b in title_candidates if b["bbox"][1] < 0.34 * p1_h]
        if not top_candidates:
            top_candidates = title_candidates[:3]
        max_size = max(b["size"] for b in top_candidates)
        title_lines = [
            b for b in top_candidates
            if b["size"] >= max_size * 0.95
        ]
        title_lines.sort(key=lambda b: (b["bbox"][1], b["bbox"][0]))
        if title_lines:
            merged_title = " ".join(b["text"] for b in title_lines)
            merged_title = re.sub(r"\s+", " ", merged_title).strip()
            xs = [b["bbox"][0] for b in title_lines]
            ys = [b["bbox"][1] for b in title_lines]
            x1s = [b["bbox"][2] for b in title_lines]
            y1s = [b["bbox"][3] for b in title_lines]
            result["metadata"]["title"] = merged_title
            result["metadata"]["title_source"] = {
                "page": 1, "bbox": [min(xs), min(ys), max(x1s), max(y1s)],
                "block_id": title_lines[0]["id"]}
            result["metadata"]["confidence"] = {
                "title": "medium (largest font in top third of page 1, noise excluded)"}
    abs_hit = [b for b in result["blocks"]
               if re.match(r"^\s*(Abstract\b|摘要\s*[:：—-]?)", b["text"], re.I)]
    if abs_hit:
        a = abs_hit[0]
        am = re.match(r"^\s*(?:Abstract\b|摘要)\s*[:：—.-]?\s*(.*)$", a["text"], re.I)
        abstract_parts = [am.group(1).strip()] if am and am.group(1).strip() else []
        for b in result["blocks"]:
            if not (a["order"] < b["order"] <= a["order"] + 10):
                continue
            if b["role"] == "heading":
                break
            if b["role"] == "body" and b["type"] in ("text", "ocr"):
                if b["page"] < a["page"] or b["page"] > a["page"] + 1:
                    continue
                if re.match(r"^\s*(Equal contribution|Listing order|[∗*†‡]\s*[A-Z])", b["text"], re.I):
                    break
                page_info = pages[b["page"] - 1] if 0 < b["page"] <= len(pages) else None
                if page_info and b["bbox"][1] > page_info["height"] * 0.82:
                    break
                abstract_parts.append(b["text"])
                if len(" ".join(abstract_parts)) > 2500:
                    break
        result["metadata"]["abstract"] = _join_lines([{"text": x} for x in abstract_parts]).strip()
        result["metadata"]["abstract_source"] = {
            "page": a["page"], "bbox": a["bbox"], "block_id": a["id"]}

    # Keywords / index terms, including content on the same line as the label.
    kw_hit = [b for b in result["blocks"]
              if re.match(r"^\s*(Keywords?\b|Index Terms\b|关键词|关键字)", b["text"], re.I)]
    if kw_hit:
        k = kw_hit[0]
        km = re.match(r"^\s*(?:Keywords?\b|Index Terms\b|关键词|关键字)\s*[:：—.-]?\s*(.*)$",
                      k["text"], re.I)
        kw_text = km.group(1).strip() if km else ""
        if not kw_text:
            following = [b for b in result["blocks"] if b["order"] == k["order"] + 1
                         and b["role"] == "body"]
            if following:
                kw_text = following[0]["text"]
        keywords = [x.strip() for x in re.split(r"[;；,，、]|\s{2,}", kw_text) if x.strip()]
        if keywords:
            result["metadata"]["keywords"] = keywords[:20]
            result["metadata"]["keywords_source"] = {
                "page": k["page"], "bbox": k["bbox"], "block_id": k["id"]}

    # DOI is restricted to the first two pages to avoid taking a cited paper's DOI.
    doi_text = " ".join(b["text"] for b in result["blocks"]
                        if b["page"] <= 2 and b["type"] in ("text", "ocr"))
    doi_match = re.search(r"\b10\.\d{4,9}/[-._;()/:A-Za-z0-9]+", doi_text)
    if doi_match:
        result["metadata"]["doi"] = doi_match.group(0).rstrip(".,;:)]}")

    # authors & affiliations (page 1, region between title and abstract)
    authors, affiliations, author_blocks = [], [], []
    if result["metadata"].get("title_source"):
        t_bottom = result["metadata"]["title_source"]["bbox"][3]
        abs_top = None
        for b in result["blocks"]:
            if b["page"] == 1 and b["role"] == "heading" and re.match(r"^\s*(Abstract\b|摘要)", b["text"], re.I):
                abs_top = b["bbox"][1]
                break
        upper = abs_top if abs_top is not None else t_bottom + 260
        for b in text_blocks_p1:
            y0 = b["bbox"][1]
            if t_bottom - 2 <= y0 <= upper and b["role"] in ("body", "heading"):
                if "@" in b["text"] or re.search(
                        r"University|Institute|Department|College|Laboratory|Inc\.?|Ltd\.?|Research|School of|Google|大学|学院|研究院",
                        b["text"]):
                    affiliations.append(b["text"])
                    name_part = re.split(
                        r"\s*[∗*†‡]+|\s+(?=@)|\s+(?=University|Institute|Department|College|Laboratory|Research|School of|Google|大学|学院|研究院)",
                        b["text"], maxsplit=1)[0].strip(" ,;，；")
                    if (re.fullmatch(r"[A-ZÀ-ž][\wÀ-ž'.-]+(?:\s+[A-ZÀ-ž][\wÀ-ž'.-]+)+", name_part)
                            or re.fullmatch(r"[\u4e00-\u9fff·]{2,4}(?:\s*[,，、]\s*[\u4e00-\u9fff·]{2,4})*", name_part)):
                        authors.extend(_split_authors(name_part))
                        author_blocks.append(b)
                elif re.search(r"[∗*†‡]", b["text"]) or re.search(r"\b[A-Z][a-z]+ [A-Z][a-z]+", b["text"]):
                    authors.extend(_split_authors(b["text"]))
                    author_blocks.append(b)
                elif (len(b["text"]) <= 100
                      and re.fullmatch(r"[\u4e00-\u9fff·]{2,4}(?:\s*[,，、]\s*[\u4e00-\u9fff·]{2,4})*", b["text"].strip())
                      and b["text"].strip() not in {"摘要", "关键词", "引言", "结论"}):
                    authors.extend(_split_authors(b["text"]))
                    author_blocks.append(b)
    if authors:
        authors = [re.sub(r"\s*[∗*†‡]+", "", a).strip(" ,;，；") for a in authors]
        result["metadata"]["authors"] = list(dict.fromkeys(a for a in authors if a))
        first_author = author_blocks[0]
        result["metadata"]["authors_source"] = {
            "page": first_author["page"], "bbox": first_author["bbox"], "block_id": first_author["id"]}
    if affiliations:
        result["metadata"]["affiliations"] = affiliations

    # post-filter: drop title/author lines misclassified as sections
    title_text = (result["metadata"].get("title") or "").strip()
    author_texts = set(result["metadata"].get("authors", []) + result["metadata"].get("affiliations", []))
    keep = []
    for s in sections:
        h = (s.get("heading") or "").strip()
        if not h:
            continue
        if title_text and (h == title_text or (len(h) >= 10 and h in title_text)
                           or (len(title_text) >= 10 and title_text in h)):
            continue
        if h in author_texts:
            continue
        keep.append(s)
    result["sections"] = keep

    result["paragraphs"] = build_paragraphs(result["blocks"])

    extracted_text = "\n".join(b["text"] for b in result["blocks"]
                               if b["type"] in ("text", "ocr"))
    garbled = extracted_text.count("\ufffd") + len(re.findall(r"\(cid:\d+\)", extracted_text))
    if garbled:
        result["uncertainty"].append({
            "item": "text encoding", "issue": f"{garbled} replacement/CID glyphs retained verbatim",
            "level": "high" if garbled > max(5, len(extracted_text) * 0.01) else "medium",
        })
    if pages and not extracted_text.strip():
        result["uncertainty"].append({
            "item": "document", "issue": "no usable text extracted; do not infer content from the filename",
            "level": "high",
        })

    result["stats"] = {
        "pages": len(pages),
        "blocks": len(result["blocks"]),
        "characters": len(extracted_text),
        "paragraphs": len(result["paragraphs"]),
        "continued_paragraphs": sum(1 for p in result["paragraphs"] if p.get("continued")),
        "sections": len(result["sections"]),
        "tables": len(result["tables"]),
        "continued_tables": sum(1 for t in result["tables"] if t.get("continued")),
        "figures": len(result["figures"]),
        "equations": len(result["equations"]),
        "footnotes": len(result["footnotes"]),
        "references": len(result["references"]),
        "scanned_pages": result["scanned"]["pages"],
        "ocr_used": result["scanned"]["ocr_used"],
        "backend": result["source"]["backend"],
    }
    return result


def _subsup_hints(block):
    hints = []
    for ln in block.get("lines", []):
        for w in ln.get("words", []) if isinstance(ln.get("words"), list) else []:
            if isinstance(w, dict) and w.get("flags", 0) & 1:
                hints.append({"text": w["text"], "kind": "superscript"})
    return hints[:20]


# ----------------------------------------------------------------------------
# CLI
# ----------------------------------------------------------------------------

def main():
    ap = argparse.ArgumentParser(description="Layout-aware structural PDF parser")
    ap.add_argument("input", help="path to PDF")
    ap.add_argument("--out", default="result.json", help="output JSON path")
    ap.add_argument("--lang", default="eng", help="tesseract language, e.g. eng, chi_sim, eng+chi_sim")
    ap.add_argument("--ocr", action="store_true", default=True, help="enable OCR for scanned pages")
    ap.add_argument("--no-ocr", action="store_false", dest="ocr", help="disable OCR")
    args = ap.parse_args()

    logger = lambda m: print(f"[parse_pdf] {m}", file=sys.stderr)
    res = parse(args.input, lang=args.lang, use_ocr=args.ocr, logger=logger)
    with open(args.out, "w", encoding="utf-8") as f:
        json.dump(res, f, ensure_ascii=False, indent=2)
    print(f"wrote {args.out}: {res['stats']['pages']} pages, "
          f"{res['stats']['blocks']} blocks, {res['stats']['tables']} tables, "
          f"{res['stats']['equations']} equations, {res['stats']['references']} references")
    return 0


if __name__ == "__main__":
    sys.exit(main())

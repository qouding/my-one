#!/usr/bin/env python3
"""Render notes.jsonl and evidence.jsonl as a deterministic human-readable audit trail."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

from common import atomic_write_text, audit_mapping, load_json, read_jsonl


def format_content(content: Any) -> str:
    if isinstance(content, str):
        return content
    if not isinstance(content, dict):
        return json.dumps(content, ensure_ascii=False)
    lines = []
    for key, value in content.items():
        rendered = json.dumps(value, ensure_ascii=False) if isinstance(value, (dict, list)) else str(value)
        lines.append(f"- **{key}**：{rendered}")
    return "\n".join(lines)


def build_markdown(result: dict[str, Any], notes: list[dict[str, Any]],
                   evidence_records: list[dict[str, Any]]) -> str:
    metadata = audit_mapping(result)
    status = metadata.get("status", result.get("status", "unknown"))
    reason = metadata.get("status_reason", result.get("status_reason", "详见 validation_report.json 与不确定项。"))
    uncertainties = metadata.get("uncertainties", result.get("uncertainties", []))
    if not isinstance(uncertainties, list):
        uncertainties = []
    lines = [
        "# 文献总结与结构化笔记", "",
        f"- 案例标识：{result.get('case_id', '')}",
        f"- 状态：{status}",
        f"- 说明：{reason}", "",
        "> 证据编号可回链至文末的逐字引文与物理页码。推断、未报告、冲突与不确定内容均单独标记。", "",
    ]
    current_type = None
    for note in notes:
        note_type = note.get("type", "note")
        if note_type != current_type:
            lines.extend([f"## {note_type}", ""])
            current_type = note_type
        lines.extend([f"### {note.get('title', note.get('note_id', 'Untitled'))}", ""])
        lines.append(f"标识：`{note.get('note_id', '')}`；论断状态：`{note.get('claim_status', 'unknown')}`")
        section_path = " > ".join(str(item) for item in note.get("section_path", []))
        if section_path:
            lines.append(f"章节：{section_path}")
        if note.get("aliases"):
            lines.append("别名：" + "、".join(str(item) for item in note["aliases"]))
        if note.get("tags"):
            lines.append("标签：" + "、".join(str(item) for item in note["tags"]))
        lines.extend(["", format_content(note.get("content", "")), ""])
        if note.get("evidence_ids"):
            lines.append("证据：" + " ".join(f"[{item}](#{str(item).lower()})" for item in note["evidence_ids"]))
        if note.get("search_scope"):
            lines.append(f"未报告判定的检索范围：{note['search_scope']}")
        if note.get("uncertainty_ids"):
            lines.append("关联不确定项：" + "、".join(note["uncertainty_ids"]))
        lines.append("")

    lines.extend(["## 不确定性与边界", ""])
    if not uncertainties:
        lines.append("未记录额外不确定项；这不等同于证明论文没有局限。")
    for item in uncertainties:
        if isinstance(item, dict):
            lines.append(f"- **{item.get('uncertainty_id', '')}｜{item.get('kind', '')}｜{item.get('status', '')}**：{item.get('statement', '')}")
    lines.extend(["", "## 证据登记表", ""])
    for record in evidence_records:
        evidence_id = str(record.get("evidence_id", ""))
        locator = record.get("locator", {})
        if not isinstance(locator, dict):
            locator = {}
        physical_page = locator.get("physical_page", locator.get("page", "?"))
        lines.extend([
            f"### {evidence_id}", "", f"<a id=\"{evidence_id.lower()}\"></a>", "",
            f"- 来源：{record.get('source_id', '')}",
            f"- 定位：物理页 {physical_page}；印刷页 {locator.get('printed_page') or '未确认'}；类型 {locator.get('kind', '未标注')}",
            f"- 章节：{' > '.join(locator.get('section_path', [])) or '未确认'}",
            f"- 块标识：{locator.get('block_id') or '未标注'}",
            f"- 逐字引文：{record.get('quote') or '[纯视觉证据，必须人工查看原图/原表]'}",
            f"- 上下文说明：{record.get('excerpt_context', '未补充')}", "",
        ])
    return "\n".join(lines).rstrip() + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", default="/app/output")
    args = parser.parse_args()
    output = Path(args.output)
    result = load_json(output / "result.json")
    if not isinstance(result, dict):
        parser.error("result.json must contain a JSON object")
    notes = read_jsonl(output / "notes.jsonl")
    evidence_records = read_jsonl(output / "evidence.jsonl")
    atomic_write_text(output / "notes.md", build_markdown(result, notes, evidence_records))
    print(json.dumps({"ok": True, "notes": len(notes), "evidence": len(evidence_records),
                      "path": str(output / "notes.md")}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

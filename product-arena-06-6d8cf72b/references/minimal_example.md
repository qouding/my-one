# 最小调用示例（虚构演示，非正式案例结果）

以下论文片段、案例 ID 和输出均为演示接口而构造，不对应任何真实论文，不得作为科学事实引用。

## 输入

`/input/case.json`：

```json
{
  "case_id": "synthetic-demo-001",
  "materials": [{"path": "synthetic.pdf"}],
  "output_contract": {
    "fields": ["research_question", "main_findings", "limitations"]
  }
}
```

`/input/task.md`：

```text
阅读论文，提取研究问题、主要发现和局限；关键结论给出页码与逐字证据。
```

假设 `synthetic.pdf` 物理第 1 页含以下虚构片段：

```text
1 Introduction
We ask whether a synthetic marker identifies group membership.
2 Methods
We analyzed 12 synthetic records.
3 Results
The marker was present in 6 of 12 records. No causal test was performed.
```

## 调用

```bash
python /skills/weekly-skill/scripts/scaffold_case.py --case /input/case.json --task /input/task.md
python /skills/weekly-skill/scripts/extract_pdf.py /input/synthetic.pdf --doc-id S001 --output /app/work/extracted/S001 --ocr never
python /skills/weekly-skill/scripts/search_source.py "marker" --extracted /app/work/extracted/S001
```

Agent 阅读后，将笔记和证据写入一个 JSON 对象，并用 `record_note.py` 登记。输入中的 `contract_fields` 设为 `["main_findings"]`，`evidence` 设为下方示意证据所需的 `source_id`、实际 `block_id`、逐字 `quote`、`kind` 和 `section_path`；脚本自动生成笔记/证据 ID 并维护答案映射。

全部合同答案写入 `/app/work/answers.json`，完成 `section_map.json` 后执行：

```bash
python /skills/weekly-skill/scripts/finalize_case.py --case /input/case.json --output /app/output \
  --answers /app/work/answers.json --status success --extracted /app/work/extracted/S001
```

该命令记录真实完成时间、渲染 `notes.md` 并执行 `--final --require-success` 校验。若材料缺失或阅读不完整，改用 `blocked` 或 `partial`，不应为通过校验而声称成功。

## 示意输出

`result.json` 的科学内容部分可写为：

```json
{
  "case_id": "synthetic-demo-001",
  "status": "success",
  "research_question": "检验虚构标志物是否识别组别归属。",
  "main_findings": "12 条虚构记录中有 6 条出现该标志物。",
  "limitations": "未执行因果检验。",
  "result": {"notes": "notes.jsonl", "evidence": "evidence.jsonl"},
  "sources": [{"source_id": "S001", "file_name": "synthetic.pdf", "sha256": "实际运行所得哈希"}],
  "field_notes": {"research_question": ["N0001"], "main_findings": ["N0002"], "limitations": ["N0003"]},
  "uncertainties": [],
  "change_records": [{"timestamp": "实际运行时间", "actor": "agent", "action": "complete_demo", "details": "虚构接口演示"}]
}
```

`evidence.jsonl` 的一条示意记录为：

```json
{
  "evidence_id": "E0001",
  "source_id": "S001",
  "locator": {"physical_page": 1, "printed_page": null, "kind": "paragraph", "section_path": ["3 Results"], "block_id": "实际提取块ID"},
  "quote": "The marker was present in 6 of 12 records.",
  "excerpt_context": "支持主要发现中的频数；若“未执行因果检验”位于另一坐标块，应另登记一条证据而非合并进同一引文。",
  "supports": "主要发现"
}
```

对应主要发现笔记 `N0002` 的 `claim_status` 为 `supported`，`evidence_ids` 为 `["E0001"]`。研究问题 `N0001` 和局限 `N0003` 分别使用研究问题句与“No causal test was performed.”所在块的独立证据。示例引文只取单个坐标块内的一句；跨块或跨页文本必须拆成多条证据，否则最终校验会以“引文与坐标块不匹配”拒绝。实际运行时，块 ID、来源哈希和时间必须由脚本或真实执行产生，不能照抄示意占位文字。

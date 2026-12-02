---
name: evidence-grounded-literature-notes
description: >-
  Read real scientific papers and produce section-aligned summaries, structured
  paper cards, atomic searchable knowledge points, translations, grounded answers,
  parameter extraction, or verification notes with verbatim evidence linked to
  physical pages, sections, blocks, figures, tables, and equations. Use for paper
  reading, literature summary, reusable structured notes, provenance-preserving QA,
  extraction, or claim checking. Preserves dynamic output contracts, handles scanned
  or multi-column materials, records uncertainty, and audits machine/human checks.
---

# 文献总结与结构化笔记：合同优先、证据回链

## 目标与硬约束

读取**实际提供的材料和任务**，先完成 `/app/output/result.json` 的全部原始合同字段，再增强章节笔记。章节结构服从论文自身论证顺序，回答范围服从 `/input/task.md`，字段服从 `/input/case.json` 的 `output_contract`。不得依赖文件名或领域标签猜内容，不提交预制答案、虚构 Benchmark、虚构运行记录或未执行的视觉/计算核验。

模型负责理解、归纳、翻译和判断；脚本只负责解析、登记、检索和校验。关键事实、数值、变量、方法条件、结论、限制和负结果必须关联证据。引文是原文逐字片段，不把译文、改写或推断放进 `quote`。

物理页码从 PDF 第一页起按 1 计数；印刷页码只有确认对应关系后才填写。区分 `supported`、`inferred`、`uncertain`、`not_reported`、`conflicting`。`not_reported` 必须附检索范围；冲突必须保留至少两个不同位置的表述；原文未给出的参数保持空值并解释，不以常识补造。

## 输出与时间预算

`/app/output` 必须包含：

- `result.json`：`case_id`、全部原始 `output_contract` 顶层字段、状态、来源、不确定性、变更记录和答案—笔记映射；
- `notes.jsonl`：一行一条结构化笔记；
- `evidence.jsonl`：一行一条证据及细粒度定位；
- `section_map.json`：确认后的章节、页界和摘要笔记 ID；
- `notes.md`：由主记录确定性生成的可读版本；
- `run_manifest.json`：真实工具版本、输入哈希和实测起止时间；
- `validation_report.json`：机器检查与仍需人工检查的事项。

`status` 为 `success`、`partial`、`unable_to_judge` 或 `blocked`。非成功状态必须给出原因和可人工接管的不确定项。**不要把部分完成伪装成成功**：最终结构校验允许诚实的中断、缺料和无法判断结果。

900 秒预算内采用以下检查点：前 20% 完成合同识别、材料提取和任务定位；50% 前让所有合同字段都有当前最佳答案及证据链接；之后补充章节摘要和知识点；最后 15% 只用于答案合并、渲染、校验和修复，不再扩展新内容。材料缺失时立即保存 `blocked`，不要耗时猜测。

## 执行流程

### 1. 初始化并读取真实合同

```bash
python /skills/weekly-skill/scripts/scaffold_case.py \
  --case /input/case.json --task /input/task.md \
  --input-dir /input --output /app/output --work /app/work
```

逐项读取合同字段的名称、类型、必填条件、嵌套结构、枚举和用户指定语言，建立“任务要求 → 合同字段 → 所需原文证据”的映射。脚本可安全重复运行以恢复进度；不要用手工重写覆盖已有笔记。

### 2. 有界提取材料

PDF 第一遍不做 OCR，先保留可用的页文本、坐标块和标题候选：

```bash
python /skills/weekly-skill/scripts/extract_pdf.py /input/实际论文.pdf \
  --doc-id S001 --output /app/work/extracted/S001 \
  --work /app/work --ocr never --deadline-seconds 240
```

UTF-8 的 TXT、Markdown、CSV、TSV、JSON 材料使用：

```bash
python /skills/weekly-skill/scripts/extract_text.py /input/实际材料.txt \
  --doc-id S002 --output /app/work/extracted/S002
```

每个来源使用独立目录，`source_id` 与来源清单一致。读取 `document.json` 的页数、警告和低文本页。页文本优先按坐标块阅读顺序拼接，以降低双栏逐行混排；标题候选仍需人工阅读确认。

只有低文本页确实影响任务时才定向 OCR，并限制页数和总时限：

```bash
python /skills/weekly-skill/scripts/extract_pdf.py /input/实际论文.pdf \
  --doc-id S001 --output /app/work/extracted/S001 --work /app/work \
  --ocr auto --ocr-pages 3,5-6 --ocr-max-pages 4 --deadline-seconds 180
```

OCR 每页完成后立即保存。缺 OCR 引擎、超时或识别失败均保留部分状态；不得声称 OCR 已执行。图表和公式必须用 `pdftoppm` 渲染相关页并实际查看，不能凭文本抽取猜图形内容。

### 3. 先找任务证据，再完整阅读

先用块检索定位问题、参数、数据、结果和限制：

```bash
python /skills/weekly-skill/scripts/search_source.py "关键词" "第二关键词" \
  --extracted /app/work/extracted/S001 --limit 12
```

检索返回可直接用于证据登记的 `block_id`。随后分段阅读 `pages.jsonl`；对任务相关页读全文，对全文范围做覆盖检查。问答任务优先读直接回答所问的段落及其必要条件；章节总结任务必须按原文顺序覆盖所有关键章节。不要只读摘要后写“全文未报告”。

双栏错序、跨页表格、公式乱码和 OCR 高风险字符应对照页面图像；无法确认则标 `uncertain`。补充材料作为独立来源，不与主文页码混用。外部资料只有任务允许时才使用，并与原文来源分开。

### 4. 事务式登记笔记与证据

使用 `record_note.py` 一次写入一条笔记及其证据，避免手工破坏 JSONL。输入 JSON 示例：

```json
{
  "type": "task_answer",
  "title": "主要发现",
  "content": "在原文给定条件下概括一个结论。",
  "claim_status": "supported",
  "section_path": ["3 Results"],
  "contract_fields": ["main_findings"],
  "evidence": [{
    "source_id": "S001",
    "block_id": "S001:p0003:b0005",
    "quote": "从该坐标块复制的逐字原文",
    "kind": "paragraph",
    "section_path": ["3 Results"],
    "excerpt_context": "该片段支持结论及其条件"
  }]
}
```

执行：

```bash
python /skills/weekly-skill/scripts/record_note.py \
  --case /input/case.json --output /app/output \
  --input /app/work/note.json --extracted /app/work/extracted/S001
```

每条文本证据只定位一个坐标块；跨块或跨页内容拆成多条证据。登记器立即核对引文与块 ID，不匹配时拒绝写入。`contract_fields` 自动建立 `result.field_notes`；**每个答案字段都必须通过该映射或字段内的 `evidence_ids` 回链**；空数组若表示“未发现项目”，也应映射到带检索范围的未报告笔记。

先写直接回答合同字段的 `task_answer`、`limitation`、`method_condition`、`negative_result` 等笔记，再按需要补充 `paper_card`、`section_summary` 和 `knowledge_point`。一条知识点只表达一个事实或关系，保留主体、客体、方向、条件、单位和适用范围；`canonical_key` 用“主体｜关系｜客体｜关键条件”去重，`aliases` 合并缩写与同义表述。

原文只有相关性时不得改写为因果；不显著、无效和负结果不得省略。推断标 `inferred` 并说明依据。翻译把译文放入 `content`，原文留在 `quote`。纯视觉证据仅在真实查看页面后设 `visual_verified=true`，且 `kind` 必须是 figure/table/equation/image；OCR 证据关联的笔记必须标 `human_review_required=true`。

### 5. 确认章节映射

在 `section_map.json` 中保留原文章节标题、编号、层级与顺序。每项包含 `section_id`、`title`、`section_path`、`start_physical_page`、`end_physical_page`、`source_block_id`、`summary_note_ids`。章节摘要记录本节目的、材料/数据、方法或论证、主要结果及与下一节的承接；不存在的要素不填，不伪造作者标题。

### 6. 合并答案并最终化

将全部合同字段写入一个答案 JSON 对象，键名必须与合同完全一致：

```bash
python /skills/weekly-skill/scripts/finalize_case.py \
  --case /input/case.json --output /app/output \
  --answers /app/work/answers.json --status success \
  --extracted /app/work/extracted/S001
```

多来源重复 `--extracted`。非成功状态使用 `--status partial|unable_to_judge|blocked`，必要时用 `--uncertainties /app/work/uncertainties.json` 明确范围。最终化会合并答案、记录实测结束时间、渲染 `notes.md` 并运行最终校验。

`--final` 检查结构完整、来源一致、答案类型和证据链接；只有成功答案才自动追加 `--require-success`。校验通过后仍须逐项阅读 warnings 和人工检查项。机器通过不等于语义正确。

### 7. 可选复用与对照

笔记检索：

```bash
python /skills/weekly-skill/scripts/search_notes.py "关键词" --output /app/output
```

只有同一输入、相同材料哈希、相同任务和可比预算下，两个真实输出都通过最终校验后，才运行 `compare_outputs.py`。它只汇总真实机器指标和实测耗时，不生成质量分；科学正确性和可用性按 `references/quality_review.md` 人工复核。

## 异常处理

| 情况 | 处理 |
|---|---|
| 材料缺失/不可读 | 初始化即标 `blocked` 并列出具体路径；完成最终化，保留空合同字段和接管说明 |
| PDF 加密、损坏或工具缺失 | 保存真实提取错误；不绕过权限，不生成正文结论 |
| 扫描页多或 OCR 不可用 | 仅定向处理任务必需页；其余页列入不确定项并写 `affected_pages`；若仍可能改变答案，状态保持部分完成 |
| 双栏错序、公式乱码 | 对照页面图像；仍不确定则标 `uncertain` |
| 图表无法文本确认 | 实际渲染查看；纯视觉证据必须人工复核 |
| 原文未报告 | `not_reported` 加具体检索范围，不以常识填空 |
| 原文冲突 | 至少两个有效锚点，并列各自表述，不取折中值 |
| 预算不足 | 先保证所有合同字段有当前最佳答案；未覆盖范围写入不确定性，标 `partial` |
| 校验失败 | 按报告修复具体字段、引文或映射；不放宽规则，不删除失败证据 |

## 完成定义

`success` 要求：任务已回答；全部合同字段存在、类型正确且所有答案字段（含表示未发现的空数组）有笔记/证据链接；全文覆盖与未读范围明确；关键结论、负结果、限制、未报告和冲突均按强度标记；来源哈希真实；无开放的初始化/缺料不确定项；可读笔记与 JSONL 同步；最终校验无错误。任一条件不满足时使用诚实的非成功状态。

字段和状态详见 `references/field_dictionary.md`、`references/evidence_and_status.md`；分任务方法见 `references/task_recipes.md`；明确虚构的接口示例见 `references/minimal_example.md`。

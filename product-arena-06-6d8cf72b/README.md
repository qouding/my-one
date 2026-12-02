# Evidence-Grounded Literature Notes

面向真实科学论文阅读任务的 Agent Skill。目标是先完整回答案例合同，再生成与论文章节对齐、字段完整、逐条回链原文且可检索复用的结构化笔记。

## 核心改进

- **合同优先**：原样保留 `case_id` 与全部 `output_contract` 字段，支持列表、字段映射、JSON Schema 及本地 `$ref`，包括名为 `title`、`type`、`status`、`run_metadata` 的合法字段。
- **答案强制回链**：每个答案字段（含表示未发现的空数组）必须通过 `field_notes` 或嵌套 `evidence_ids` 关联笔记/证据；最终校验检查类型、嵌套必填属性、枚举和数组项。
- **细粒度证据**：引文同时匹配物理页与坐标块；跨块文本必须拆分。冲突需两个独立锚点，未报告需检索范围，OCR 笔记需人工复核标记。
- **有界执行**：PDF 原生解析先落盘；OCR 默认关闭，可按页启用，并受页数、单命令和全局时限约束，每完成一页即保存。
- **事务写入与恢复**：初始化可安全恢复；单条笔记及证据经锚点核验后统一提交，普通写入异常会回滚；最终化统一合并答案、记录实测时间、渲染和校验。
- **诚实降级**：缺料、加密、扫描页、预算耗尽均可形成结构合规的 `partial`/`blocked` 结果，不强迫伪装成功。
- **真实对照**：对照工具拒绝未通过最终校验或输入哈希不同的运行，不虚构 Benchmark 或人工质量分。

## 依赖

- Python 3.10+，脚本仅使用标准库；
- Poppler：`pdftotext`、`pdfinfo`、`pdftoppm`；
- 可选 Tesseract OCR，语言包取决于实际安装；
- 无网络服务、私有文件或未说明的手工依赖。

评测时将整个目录安装为 `/skills/weekly-skill`。本地使用时可把命令中的该路径替换为实际目录。

## 最小流程

```bash
python /skills/weekly-skill/scripts/scaffold_case.py \
  --case /input/case.json --task /input/task.md \
  --input-dir /input --output /app/output --work /app/work

python /skills/weekly-skill/scripts/extract_pdf.py /input/实际论文.pdf \
  --doc-id S001 --output /app/work/extracted/S001 \
  --work /app/work --ocr never --deadline-seconds 240

python /skills/weekly-skill/scripts/search_source.py "关键词" \
  --extracted /app/work/extracted/S001
```

阅读真实页文本后，用一个 JSON 文件描述笔记及其逐字证据，并事务式登记：

```bash
python /skills/weekly-skill/scripts/record_note.py \
  --case /input/case.json --output /app/output \
  --input /app/work/note.json --extracted /app/work/extracted/S001
```

完成全部合同答案和 `section_map.json` 后：

```bash
python /skills/weekly-skill/scripts/finalize_case.py \
  --case /input/case.json --output /app/output \
  --answers /app/work/answers.json --status success \
  --extracted /app/work/extracted/S001
```

部分完成、无法判断或缺料时使用相应非成功状态。`--final` 校验允许这些诚实状态；`--require-success` 才额外要求完整、已回链的答案。

完整工作流见 [SKILL.md](SKILL.md)。[references/minimal_example.md](references/minimal_example.md) 中的材料与结果均为明确标记的虚构接口演示，不是正式案例答案。

## 文件说明

| 文件 | 用途 |
|---|---|
| `SKILL.md` | 触发条件、合同优先工作流、时间预算、异常处理和完成定义 |
| `scripts/common.py` | 合同解析、类型检查、哈希、多文件异常回滚及审计字段工具 |
| `scripts/scaffold_case.py` | 初始化/恢复输出，发现材料并保留全部合同字段 |
| `scripts/extract_pdf.py` | 页文本、坐标块、标题候选和有界 OCR |
| `scripts/extract_text.py` | 将 UTF-8 文本材料适配为同一证据布局 |
| `scripts/search_source.py` | 在写笔记前检索原文块并取得准确块 ID |
| `scripts/record_note.py` | 事务式登记笔记与证据，立即核验引文并建立答案映射 |
| `scripts/render_notes.py` | 确定性生成可读 Markdown 与证据登记表 |
| `scripts/search_notes.py` | 按关键词、类型、章节和状态检索笔记及证据 |
| `scripts/finalize_case.py` | 合并合同答案、记录实测时间、渲染并最终校验 |
| `scripts/validate_output.py` | 动态合同、Schema、证据、来源、状态和文档新鲜度校验 |
| `scripts/compare_outputs.py` | 比较两个输入一致且最终校验通过的真实运行 |
| `scripts/self_test.py` | 无外部依赖的虚构回归案例，覆盖合同、提取、证据、最终化、对照和异常 |
| `schemas/` | 结果、笔记和证据的 JSON Schema；动态合同由校验器处理 |
| `references/` | 字段字典、证据规范、分任务方法、质量复核和接口示例 |

## 输出与状态

`result.json` 的原始合同字段始终位于顶层。审计元数据通常也在顶层；若合同声明了同名字段（如 `status`），则审计值保存在 `run_metadata`，避免覆盖原合同字段；若合同本身声明 `run_metadata`，审计值改存 `_literature_audit`。`field_notes` 记录答案字段到笔记 ID 的映射。

结构化主记录为 `notes.jsonl` 和 `evidence.jsonl`；`notes.md` 是确定性可读快照。`validation_report.json` 区分机器检查与人工检查，不把引文匹配当作语义正确性的证明。

## 适用范围与限制

适用于科学 PDF 及 UTF-8 文本材料的章节总结、论文卡片、知识点提取、原文问答、翻译、参数提取和复核记录。复杂排版、公式密集、图像承载核心结论或扫描材料需要额外视觉复核。OCR 可能误识别上下标、希腊字母、负号、表格列和科学计数法。

跨论文综合、外部事实核验和计算复现只有在任务明确授权且实际执行后才能写入。未测量值保持 `null`，不估算冒充实测。

## 验证与维护

当前版本：`2.0.0`。运行 `python /app/submission/scripts/self_test.py` 可执行无外部依赖的合成回归。开发自测覆盖合同字段变体、字段名冲突、缺料、错误类型、错误块锚点、非法视觉核验、OCR 不可用、全局超时、非法 JSONL 和可恢复写入；这些是合成样例的功能测试，不是正式 Benchmark 成绩。

修改后应重新运行语法、合同、端到端和异常回归，并同步更新 SKILL、字段字典与示例。不得纳入正式测试答案、隐藏案例或平台白板。

本题 GitHub 公开链接项按提交者决定跳过；`GITHUB_URL.txt` 保留 `UNSET`，该项按赛题规则记 0 分，不虚构链接。

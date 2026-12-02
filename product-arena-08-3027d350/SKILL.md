---
name: scientific-pdf-parser
description: "科研/学术 PDF 的可复核结构化解析与文献问答。按原版面提取正文、章节、表格、图注、公式、脚注和参考文献，保留页码、bbox、block_id 证据；处理双栏阅读顺序、跨行断词、中英文元数据、扫描件 OCR 与后端降级。适用于解析论文、阅读 PDF、提取文字/表格/参考文献、依据原文回答论文问题、PDF 转结构化、extract text/tables/figures/references、文献文档解析。"
---

# 科研 PDF 结构化解析与循证问答

目标不是生成一段“像全文”的文本，而是完成 **提得全、排得对、拆得清、核得回**：内容完整、顺序正确、结构可用、每项答案能回到真实 PDF 证据。任何无法从材料确认的字段都必须留空并说明，不得依据文件名、常识或模型记忆补齐。

## 1. 先读真实输入

必须读取 `/input/case.json` 与 `/input/task.md`，确认：

1. `case_id`；
2. PDF 的真实路径（不能只凭文件名推断内容）；
3. `output_contract` 要求的**全部原始字段名**。最终这些字段既放在 `output_contract` 对象中，也逐项放在 `result.json` 顶层，避免严格字段检查漏读。

运行环境工作目录固定为 `/app/work`，交付目录固定为 `/app/output`。

## 2. 一条命令完成确定性提取

脚本与本 `SKILL.md` 同目录，正常安装于 `/skills/weekly-skill`。执行：

```bash
SKILL_ROOT=""
for d in /skills/weekly-skill /app/submission "$(pwd)"; do
  if [ -f "$d/scripts/run_case.py" ]; then SKILL_ROOT="$d"; break; fi
done
[ -z "$SKILL_ROOT" ] && SKILL_ROOT="$(dirname "$(dirname "$(find /skills /app -name run_case.py 2>/dev/null | head -1)")")"
python3 "$SKILL_ROOT/scripts/run_case.py" \
  --input-dir /input --work-dir /app/work --output-dir /app/output \
  --lang eng+chi_sim
```

该命令先写一个诚实的部分结果，再自动发现 PDF、提取并生成：

- `/app/work/parse.json`：完整版面解析与页码/坐标证据；
- `/app/work/answers.json`：按原始 `output_contract` 建立的答案对象；只有标题、作者、摘要、关键词、DOI 等能直接由元数据支持的字段会自动填写，其余保持 `null`；
- `/app/work/evidence.json`：答案字段到 `{page,bbox,block_id}` 的映射；
- `/app/work/input_manifest.json`：实际输入与字段清单；
- `/app/output/result.json`：当前可交付的部分结果，避免后续步骤失败时完全无输出。

解析器按 **PyMuPDF → pdfplumber → pdftotext -bbox-layout** 降级；缺少任一 Python 包不会直接崩溃。只有全部后端均无可用文字时，才尝试一次 `python3 -m pip install --quiet pymupdf pdfplumber` 后重跑。不要为了安装依赖反复耗时。

`parse.json` 包含：

- `metadata`：标题、作者、摘要、关键词、DOI 及来源；
- `blocks` / `reading_order`：带页码、bbox、角色的文本块；双栏左栏读完再读右栏，跨栏元素按纵向位置插入；
- `sections`：编号与标题分离的多级章节；
- `paragraphs`：正文段落及有明确证据的跨页续接（保留 `pages/bboxes/block_ids`）；
- `tables`：结构化 `rows`、Markdown、HTML、低置信 rowspan/colspan 标记、表头行数；仅在题注明确含“续表/continued”时合并跨页续表并去除重复表头；
- `figures`、`equations`（重叠碎片保守合并、编号与上下标提示，保留 `fragments`）、`references`、`footnotes`、`headers_footers`；
- `scanned` / `uncertainty` / `stats`：扫描页、OCR 状态、乱码和不可读项。

不要把整份大型 JSON 全读进模型上下文。用 Python 按 `metadata`、`sections`、指定页码或关键词检索相关块。

## 3. 校验版面，再回答任务

至少核对首页、一个双栏正文页和一个表/图/公式页；有扫描页时额外核对扫描页。可使用运行环境的 PDF 渲染/图像工具查看原页，与 `parse.json` 对照：

- 英文跨行断词是否还原，中文是否缺字或乱码；
- 双栏是否串栏，标题/图注是否误并入正文；
- 表格行列、公式编号、参考文献续行是否对应原页；
- 页眉、页脚、页码是否与正文分离。

可先运行结构自检（不依赖正式案例答案）：

```bash
python3 "$SKILL_ROOT/scripts/self_test.py" --pdf "<PDF路径>"
```

发现问题时记录到 `uncertainty`，必要时用渲染页复核具体数值。**不得为了让结果“完整”而改写看不清的原文。**

## 4. 逐字段填写答案与证据

阅读任务问题，编辑 `/app/work/answers.json`：每个原始字段都必须存在，答案应直接、完整、针对所问，不能仅粘贴全文。

同时编辑 `/app/work/evidence.json`：

```json
{
  "答案字段名": {"page": 3, "bbox": [50.0, 120.0, 550.0, 180.0], "block_id": "p3b4"}
}
```

规则：

1. 每个非空答案字段都要有证据；`block_id` 必须来自 `parse.json`，页码从 1 开始；
2. 数值、表格单元格、公式编号等关键答案必须回到对应区块核对，不能只凭摘要或常识回答；
3. 一个答案来自多处时，可使用该字段的证据列表，或在 `sources` 中补充其它位置；
4. 未报告、无法判断、材料冲突、OCR 不可用时，答案保持 `null` 或明确写“材料未报告”，并在 `uncertainty` 中指明同名字段与原因；
5. 禁止虚构证据坐标、文献、数值或结论。

## 5. 最终组装并自动验收

```bash
python3 "$SKILL_ROOT/scripts/finalize_case.py" \
  --input-dir /input --work-dir /app/work --output-dir /app/output
```

 finalize 会调用构建器并运行 `validate_result.py`。只有全部答案非空且有证据时才默认 `success`；有空字段时默认 `partial`。如确需指定状态：

```bash
python3 "$SKILL_ROOT/scripts/finalize_case.py" --status partial \
  --status-reason "第5页为扫描件且OCR不可用；其余字段已依据原文完成"
```

校验失败必须修复后重跑，不能忽略。最终 `/app/output/result.json` 至少具有：

```json
{
  "case_id": "输入中的 case_id",
  "status": "success | partial | failed | unanswerable",
  "status_reason": "非 success 必填，success 也可简述",
  "output_contract": {"原始答案字段": "答案"},
  "原始答案字段": "同一答案同时暴露在顶层",
  "result": {
    "metadata": {}, "full_text": "", "paragraphs": [], "sections": [],
    "tables": [], "figures": [], "equations": [], "references": [],
    "footnotes": [], "headers_footers": [], "stats": {}
  },
  "evidence": {},
  "sources": [],
  "uncertainty": [],
  "change_log": []
}
```

## 6. 四条质量硬规则

1. **提得全**：正文、图注、脚注、参考文献逐项保留；页眉页脚单列；扫描页不能用猜测补齐。
2. **排得对**：按版面阅读顺序输出；不串栏、不漏行、不把相邻段落无分隔拼接。
3. **拆得清**：章节层级、表格行列、公式编号与上下标、参考文献条目结构化，不只给长文本。
4. **核得回**：答案与关键提取结果均可定位到原文页码和区块；证据不足时降低状态并明示限制。

## 7. 异常处置

| 情况 | 必须采取的动作 |
|-|-|
| PDF 缺失/加密/损坏 | 写明实际错误；状态为 `failed` 或 `unanswerable`，不臆测内容 |
| 无文字层扫描件 | 尝试 OCR；失败则逐页标注，答案留空或 `partial` |
| 图片型表格/公式 | 保留位置、编号和可读文字；不能可靠拆分时注明 |
| 乱码/CID 缺字 | 保留原字符并记录 `uncertainty`，不擅自“修复” |
| 材料之间冲突 | 列出两处证据与冲突，不选择更符合预期的一处 |
| 时间不足 | 保留已生成的部分结果，说明未完成字段和可人工接管位置 |

重复运行应保持确定性提取结果稳定；模型只对证据支持的语义答案负责，不得伪造运行日志、分数、成本或已完成检查。

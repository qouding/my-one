# scientific-pdf-parser —— 科研 PDF 结构化解析 Skill

将科研论文 PDF 转为**完整、有序、结构化、可回查**的结果，并在文献问答中把每项答案绑定到真实页码与区块证据。适用于正文/章节/表格/图注/公式/脚注/参考文献提取，以及要求循证回答的文献阅读任务。

## 质量目标与实现

| 质量轴 | 实现方式 |
|-|-|
| 提得全 | 保留正文、图注、脚注、参考文献；页眉页脚、页码、水印单列；扫描页和乱码不臆补 |
| 排得对 | 版面列检测与分栏阅读顺序；整栏元素按纵向位置插入；英文跨 span 空格和跨行断词恢复 |
| 拆得清 | 多级章节、表格 `rows`/Markdown/HTML、低置信合并单元格标记、显式跨页续表合并、公式碎片合并与编号、跨页段落续接 |
| 核得回 | 区块、表格、图、公式和参考文献保留 `page`+`bbox`；答案另有 `evidence` 映射并由校验器检查 |

## 文件结构

```text
SKILL.md
scripts/
  run_case.py          # 统一入口：发现 /input、先写部分结果、解析、建立契约字段
  parse_pdf.py         # 布局感知解析器与三级后端降级
  build_result.py      # 生成最终 JSON 信封，答案字段同时顶层展开
  finalize_case.py     # 读取人工/Agent 审核后的答案与证据，组装并验收
  validate_result.py   # 字段、状态、证据和 block_id 的硬校验
  self_test.py         # 无依赖结构单元测试 + 可选真实 PDF 冒烟测试
examples/
  example_case.json
  example_result.json
requirements.txt       # 可选增强后端；标准库 + pdftotext 也可运行
```

## 在评测环境中的最小调用

```bash
python3 /skills/weekly-skill/scripts/run_case.py \
  --input-dir /input --work-dir /app/work --output-dir /app/output
```

随后根据任务阅读 `/app/work/parse.json`，填写：

- `/app/work/answers.json`：原始 `output_contract` 的每个字段；不能确认的保持 `null`；
- `/app/work/evidence.json`：每个非空答案对应 `{page,bbox,block_id}`。

最后执行：

```bash
python3 /skills/weekly-skill/scripts/finalize_case.py \
  --input-dir /input --work-dir /app/work --output-dir /app/output
```

最终文件为 `/app/output/result.json`。有空答案时只能为 `partial`；全部字段非空且有证据时才可为 `success`。校验失败必须修复后重跑。

## 单独解析一份 PDF

```bash
python3 scripts/parse_pdf.py paper.pdf --out parse.json --lang eng+chi_sim
```

后端按以下顺序自动降级，导入失败、加密或字体异常不会导致整个流程直接崩溃：

1. **PyMuPDF**：span/行/块坐标、字号、图像与表格；
2. **pdfplumber**：词级坐标与表格；
3. **pdftotext -bbox-layout**：按行重建段落，以词高估计字号，再进行标题和栏位判断。

无文字层页面会尝试 `pdftoppm` + `tesseract` OCR；仅选择实际安装的语言包。OCR 不可用、加密或损坏时保留错误与不确定性，不根据文件名编造内容。

## 输出要点

`parse.json` 主要字段：

- `metadata`：`title/authors/affiliations/abstract/keywords/doi` 及来源；
- `blocks`/`reading_order`：带 `id/page/bbox/role/order` 的原文块；
- `sections`、`tables`、`figures`、`equations`、`references`、`footnotes`；
- `headers_footers`、`scanned`、`uncertainty`、`stats`。

`result.json` 同时包含：

- `case_id/status/status_reason`；
- `output_contract` 对象及每个原始答案字段的顶层副本；
- `result`（结构化全文证据；`parsed` 为兼容别名）；
- `evidence/sources/uncertainty/change_log`。

## 已执行验证

以下为实际运行结果，不是模拟评分：

| 测试材料 | 后端 | 核验结果 |
|-|-|-|
| Attention Is All You Need（15 页） | PyMuPDF | 8 位作者、25 个章节、4 张表、3 个图区、51 个公式块、40 条参考文献；386 个段落，其中 4 个跨页续接；含 3.2.1 层级与跨行空格断言 |
| 同一论文，强制禁用 PyMuPDF/pdfplumber | pdftotext | 39,749 字符、8 位作者、40 条参考文献；后端降级与完整性断言通过 |
| A Comprehensive Survey on Graph Neural Networks（22 页双栏） | PyMuPDF | 6 位作者、26 个章节、8 张表、13 个图区、174 个公式块、173 条参考文献；481 个段落，其中 7 个跨页续接 |
| XeLaTeX 中文双栏夹具 | PyMuPDF | 中文标题/作者/摘要/关键词、1 张表、1 个公式块、2 条参考文献；中文契约字段及证据校验通过 |
| 结构单元测试与真实 PDF 冒烟测试 | `self_test.py` | 公式碎片合并、独立编号保护、显式续表合并与重复表头去除、rowspan/colspan 低置信标记、跨页段落和脚注拆分共 7 组断言通过 |
| 图片型扫描页 | PyMuPDF | 正确标记第 1 页无文字层；本机无 tesseract 时给出高等级不确定性 |
| AES 加密 PDF | 全部后端 | 0 页、保留真实解密错误，不伪造内容 |

## 限制

- 公式提供位置、编号、Unicode 和上下标提示，不保证完整 LaTeX 重建；
- 图片型表格/复杂合并单元格不能可靠还原时只保留位置并标注；
- 三栏以上、环绕排版、竖排仍属启发式；
- OCR 质量受分辨率和语言包影响；
- 自动填充仅覆盖直接可证的元数据，语义问答必须由 Agent 阅读证据后完成。

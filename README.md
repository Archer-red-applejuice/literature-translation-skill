# Literature Translation Skill

一个可独立运行的科研文献翻译工作流，聚焦**术语一致、段落完整、关系准确、证据可核**。交付的是 Agent 可调用的 Skill，不是某篇论文的预制译文。

## 能力

- PDF 四级抽取降级：`fitz → pypdf → pdftotext → stdlib`；也接受 OCR／文本输入。
- 稳定 `pid/sid/page` 锚点、跨页断词接续、运行页眉页脚清理、语义边界分块。
- 输入术语表继承、全篇唯一译名、出现位置索引和冲突检测。
- 数字、单位、公式、变量、图表编号、引用、DOI/URL 的原样保留检查。
- 否定、条件、让步、因果与不确定措辞的人工复核清单。
- 任务指令台账（`requirements.json`）与候选术语抽取（`candidate_terms.json`），避免空术语表“满分假象”。
- 表格与公式段落保留 `layout_source` 换行结构，多列数字行不再误判为章节标题。
- 逐段双语 Markdown、结构化 JSON、规范词汇表和独立验证报告。
- 原始 `output_contract` 同名字段优先，常见别名映射与图注／表格／公式／参考文献派生视图。

## 依赖与路径

Python 3.10+，仅标准库即可支持文本输入与全部核验。PDF 抽取按环境自动选择 `fitz`、`pypdf` 或 `pdftotext`，不会为某一级抽取器缺失而中止。扫描件需要环境已有 OCR 工具；无法 OCR 时诚实阻塞。

评测安装路径：`/skills/weekly-skill`。输入：`/input/case.json`、`task.md` 与实际 PDF／术语表。中间文件：`/app/work`。结果：`/app/output`。

## 最小调用

```bash
SKILL_DIR=/skills/weekly-skill
python3 "$SKILL_DIR/scripts/pipeline.py" prepare --case /input/case.json --work /app/work
# Agent 阅读 task/chunks，编辑 scope.json、glossary.json，逐块写 translations/chunk_*.json 和 extra.json
python3 "$SKILL_DIR/scripts/pipeline.py" finalize --work /app/work --output /app/output
python3 "$SKILL_DIR/scripts/pipeline.py" verify --result /app/output/result.json
```

完整指令必须阅读 `SKILL.md`。合成输入与示意输出见 `examples/`，不能代替实际案例运行。

## 结果结构

`result.json` 中 `translations[]` 每项包括段落号、章节、页码、原文、译文、译法依据、原文 SHA-256 和逐项质量检查。`verification.json` 将阻塞错误与语义复核警告分开；机械指标不等于完整语义等价证明。

| 指标 | 完成目标 | 含义 |
|---|---:|---|
| coverage | 1.0 | 必需 pid 的翻译覆盖率 |
| protected_token_rate | 1.0 | 抽取出的科学记号按出现次数保留率 |
| glossary_consistency_rate | 1.0 | 原文出现锁定术语时译文采用规范译名的比例 |
| requirement_coverage | 1.0 | task 非问答指令在 `requirements[]` 中关闭的比例 |
| candidate_term_rate | 1.0 | 候选术语被采纳或显式忽略的比例（术语补充提示） |
| answer_quote_rate | 1.0 | 已提供答案 quote 的归一化定位通过率 |
| contract coverage | 1.0 | 原始合同字段具有非 null 内容的比例 |

## 验证与维护

```bash
python3 scripts/pipeline.py selftest --tmp /tmp/translation-selftest
python3 -m unittest discover -s tests -q
```

当前本地测试使用明确标注的合成文本，覆盖正确路径及漏数字、漏术语、重复段号、跨页断词、页眉清理、范围控制、术语冲突、无效答案证据、合同缺字段与分块完整性。实测记录见 `SELF_EVAL.md`。

维护新学科时更新规范术语表，不修改抽取后的 source。新增字段优先在 `extra.json` 中提供同名字段；确需通用别名时同步修改 `ALIASES` 和测试。验证器的语义 marker 只能提示复核，不能自动改写译文。

---
name: literature-translation
description: 将英文学术论文或指定段落翻译为可复核的逐段双语对照，锁定术语译名并保护数字、单位、公式与引用。Use when a task asks to translate a scientific paper, produce bilingual paragraph alignment, apply a terminology glossary, verify a translation, or answer case questions with source evidence. Supports long PDF chunking, cross-page continuation, output contracts, and OCR/text-ingest fallback.
---

# 文献翻译：术语锁定、逐段对齐与译后核验

本 Skill 交付**真实运行产生的逐段译文**，不提交预制答案。程序负责抽取、分块、定位、数字与公式核验、合同覆盖和渲染；Agent 负责术语选择、翻译、语义复核与问答。

## 一、硬规则

1. **先读任务。** 读取 `/input/case.json`、`task.md` 和原始材料，确定源语言、目标语言、翻译范围、用户术语表、问题清单和 `output_contract`；不得根据文件名或领域标签猜测内容。
2. **翻译而非概述。** 覆盖任务要求的标题、摘要、正文、图题、表题、表头、公式与编号以及引用标记。除任务明确排除外，不得用摘要、改写或大意替代逐段翻译。
3. **范围一一对应。** `scope.json.required_ids` 中每个 `pid` 必须有一条译文；不得漏段、重复、换号、重排或自造段落。排除范围必须有任务依据并写入 `excluded_ids` 和 `scope_reason`。
4. **原文不改。** 不修改 `manifest.json` 或 chunk 的 `source`。跨页、跨栏或 OCR 可疑之处在 `uncertainty` 说明；不得将无法辨读内容补成看似确定的事实。
5. **术语先锁定。** 用户给定术语优先；同一 `source` 只保留一个规范 `target`。标题、摘要、正文、图注、结论使用同一译名。后文新增或修正术语时，必须回查并修订前文；冲突未解决不能标 `complete`。`candidate_terms.json` 中的候选术语要逐一采纳进 `glossary.json`，或在 `extra.json.term_dispositions` 里说明“忽略”及原因，避免术语表为空时机器指标出现满分假象。
6. **保护科学记号。** 数字、小数点、正负号、指数、百分比、范围、单位、变量、公式、图表号、公式号、引文编号、DOI 和 URL 原样保留；不得擅自换算单位、改有效数字、把 `[1]` 改成 `[2]` 或丢失否定号。
7. **关系不降格。** 逐项检查否定、条件、让步、因果、比较、指代与不确定措辞。`only`、 `unless`、 `not`、 `however`、 `may` 等不得漏译或强化；原文是相关性时不得译成因果关系。
8. **每段可回链。** 每条译文由脚本附带 `pid/sid/pages`、原文和 SHA-256。普通段落不必重复写译法说明，程序会依据保护记号、应用术语和待复核语义关系自动生成 `translation_notes`；仅在术语取舍、歧义消解、跨页衔接或特殊记号处理需要说明时，由 Agent 补充具体依据。
9. **问题单独回答。** `task.md` 的每个问题在 `extra.json.answers[]` 中有独立条目，`question` 原样照抄，`answer` 先给直接答案，`evidence_pids` 指向支撑段。尽可能增加 `evidence:[{pid,quote}]`，`quote` 从该段原文复制，由 `locate_quote` 核验。未报告就如实写未报告，不能用翻译推测答案。除问答外，`requirements.json` 中的每条任务指令（翻译范围、术语、图表、公式、输出文件、指定字段等）也要在 `extra.json.requirements[]` 用对应 `id` 逐条关闭。
10. **合同同名字段优先。** `prepare.json.contract_fields` 中的每个字段都要在 `extra.json` 顶层以**同名字段**提供语义适配的内容。程序提供常见别名及 captions/tables/equations/references 派生视图，但别名不能替代对具体合同类型的判断。未知字段写 `null`，同时在 `uncertainty` 解释，不得编造内容凑覆盖率。
11. **状态诚实。** 漏译、证据失败、术语冲突、保护 token 改变或合同缺字段，结果必须保持 `partial`；没有可用译文且输入阻塞时为 `blocked`。语义 marker 未命中是人工复核警告，不应机械判定误译。
12. **一次 prepare，多次 finalize。** 翻译修订只替换对应 `translations/chunk_*.json` 和 `extra.json`，不要重复抽取。每个 chunk 翻译后立即落盘，避免长文最后丢失全部工作。

## 二、标准工作流

设 Skill 根目录为 `SKILL_DIR`，评测中通常为 `/skills/weekly-skill`。工作目录为 `/app/work`，最终产物为 `/app/output`。

### Step 1 — 抽取、锚定与分块

```bash
python3 "$SKILL_DIR/scripts/pipeline.py" prepare \
  --case /input/case.json --work /app/work --chunk-chars 12000
# PDF 不在 /input 时加 --pdf /path/paper.pdf
```

抽取优先级为 `fitz → pypdf → pdftotext → stdlib`，无强制第三方库。仅当前级失败或无文本时才降级。

阅读 `prepare.json`，确认：

- `status`、`warnings`、`extractor`、`pages_seen`；
- `task_md` 的全部要求、`task_requirements` 和 `contract_fields`；
- `candidate_term_count` 与 `requirements.json` 中的非问答任务指令；
- `paragraph_count/chunk_count` 是否在模型请求预算内；
- 稀疏页、跨页异常、双栏错序、公式或图片表格风险。

分段文件位于 `chunks/chunk_*.json`。每个段落有稳定 `pid`、章节 `sid`、页码、类型、原文、`layout_source`、保护 token 和前后文。不要整读超长 `manifest.json`；按 chunk 处理。所有 chunk 合起来覆盖全部段落，程序不会因页均预算而删减高密度章节。表格与公式段落保留 `layout_source` 的换行结构，翻译时保持行列对应。

若 `--max-pages` 截断或页面无文字层，必须保留警告；不得把前 200 页表述为全文。已有 OCR／文本抽取时直接复用：

```bash
python3 "$SKILL_DIR/scripts/pipeline.py" prepare \
  --case /input/case.json --work /app/work \
  --pdf /path/paper.pdf --text-file /app/work/ocr_pages.txt
```

`ocr_pages.txt` 使用 UTF-8，页间以换页符 `\f` 分隔；在 `uncertainty` 标明 OCR 及识别风险。

### Step 2 — 固定范围与术语表

编辑 `scope.json`：

- 全文翻译：保留默认全部 `required_ids`；
- 指定页码／章节／段号：只纳入对应 pid，其他放入 `excluded_ids`；
- 说明范围依据。若任务要求全文，不得为了节省预算自行排除参考文献、图注、公式或表格。

编辑 `glossary.json`：

```json
{
  "terms": [
    {"source": "retrieval-augmented generation", "target": "检索增强生成", "note": "首次出现可给英文缩写 RAG"},
    {"source": "RAG", "target": "RAG", "note": "缩写不另译"}
  ]
}
```

先使用输入案例或 `glossary/terminology` JSON/CSV 中给定译名，再扫描标题、摘要、 headings、captions 和高频领域词补充。通用词不必全部入表；重点收录同义易混词、缩略语、核心方法、材料／基因／化合物名称和任务指定术语。阅读 `candidate_terms.json`：候选缩略语、连字符术语与重复出现 ≥2 次的内容词，应采纳进 `glossary.json`，或写入 `extra.json.term_dispositions`（`{"term": "...", "action": "ignore", "reason": "..."}`）说明忽略理由。

### Step 3 — 逐块真实翻译

每个 `chunks/chunk_NNN.json` 对应写入 `translations/chunk_NNN.json`：

```json
{
  "chunk_id": "C001",
  "translations": [
    {
      "pid": "P000001",
      "translation": "1. 引言",
      "translation_notes": "章节标题直译，保留编号。"
    }
  ],
  "glossary": []
}
```

只输出该 chunk 声明的 pid，不要翻译 `context_before/context_after`；它们仅用于消解衔接与指代。严格参考 canonical glossary，不要在 chunk 内给同一术语另起译名。确需新增术语时加入 `glossary`，并统一回写主术语表。

翻译要求：

- 采用准确、连贯的学术目标语，保留原句的事实强度、逻辑主体和限定范围；信息不全时选择保守译法，不写“显然”“证明”等原文没有的强化措辞。
- 长句可按目标语习惯拆句，但不得删除附带条件或改变因果方向。代词所指不明确时保留可核对的指称并在 notes 标注。
- 公式、变量、单位和引文直接照抄。表格行行对应；图片中的公式／表头若无法可靠恢复，显式标 `[图像内容待人工确认]` 并列入 uncertainty。
- 参考文献是否翻译题名遵循 task；未要求时保留原始著录信息，不翻译作者、期刊名、DOI 与页码。
- 一段无法翻译时仍保留该 pid，`translation` 使用 `[未译：具体原因]`，`translation_notes` 给出人工接管位置，并在 `extra.json` 标 `partial`。

完成首个 chunk 后可先运行一次 finalize，获得诚实的 `partial` 骨架；之后每增加若干 chunk 重跑 finalize，而不是等所有内容只在内存中完成。

### Step 4 — 写任务适配层 `extra.json`

```json
{
  "status": "complete",
  "source_language": "en",
  "target_language": "zh-CN",
  "summary": "已完成任务范围内逐段翻译、术语统一与译后核验。",
  "answers": [
    {
      "question": "task.md 中的原问题",
      "answer": "直接回答，保留条件与数字。",
      "evidence_pids": ["P000012"],
      "evidence": [{"pid": "P000012", "quote": "从该段复制的原文句子"}]
    }
  ],
  "uncertainty": [],
  "limitations": [],
  "change_log": ["建立范围与术语表", "逐块翻译", "修订保护 token 与术语问题"],
  "requirements": [
    {"id": "R001", "text": "翻译摘要并保留全部数字", "status": "done"}
  ],
  "term_dispositions": [
    {"term": "et al.", "action": "ignore", "reason": "拉丁缩写不另译"}
  ],
  "output_contract中要求的其他同名字段": "按原合同语义填写"
}
```

没有问题清单时 `answers` 留空；没有额外指令时 `requirements` 留空。目标语言默认不能越权覆盖 task；中英互译或多语案例必须按任务设置。`summary` 只描述本次实际完成度，不虚构质量增益或评测分数。

### Step 5 — 合并与机器核验

```bash
python3 "$SKILL_DIR/scripts/pipeline.py" finalize \
  --work /app/work --output /app/output
python3 "$SKILL_DIR/scripts/pipeline.py" verify \
  --result /app/output/result.json
```

目标值：

- `coverage = 1.0`，且 `missing_pids/duplicate_pids/unknown_pids` 为空；
- `protected_token_rate = 1.0`；
- `glossary_consistency_rate = 1.0`，且 `glossary_conflicts` 为空；
- `requirement_coverage = 1.0`，`requirement_problems` 为空；
- `contract_check.coverage = 1.0`；
- 所有答案证据 pid 有效，所给 quote 均通过定位核验；
- `candidate_terms_unresolved` 为空或全部显式处置（该指标是术语补充提示，不单独立即判错）。

逐条处理 `verification.json`：

- `missing_or_changed_protected_tokens`：回到 chunk 原文逐项恢复数字、单位、公式或引用；
- `canonical_glossary_not_applied`：使用规范译名或说明为何该处不适用，不能只改检查器；
- `semantic_marker_requires_review`：人工比较原句与译文，确认存在其他正确译法后可保留，并在 notes/uncertainty 解释；
- `requirement_problems`：在 `extra.json.requirements[]` 用对应 `id` 补齐完成状态；
- `candidate_terms_unresolved`：采纳进术语表或在 `term_dispositions` 说明忽略；
- `contract_check.missing`：在 `extra.json` 用合同同名字段补齐真实内容；
- `answer_problems`：替换错误 pid 或从原文复制可定位 quote。

### Step 6 — 交付

`/app/output` 必须包含：

- `result.json`：`case_id/status/summary/metadata/glossary/translations/answers/verification/uncertainty/limitations/sources/change_log/artifacts/contract_check`，以及全部原始合同字段；
- `bilingual.md`：每段原文、译文、译法依据、页码与 pid；
- `glossary.json`：规范术语及出现段落；
- `verification.json`：覆盖、保护 token、术语、语义复核、问答证据与异常明细。

最后只读检查 `result.json` 可解析、`case_id` 一致、`status` 与实际一致，且译文字段不是由原文机械复制冒充翻译。上述检查全部通过后才可标 `complete`。

## 三、预算与降级

64 次模型请求、900 秒、单次回复 16384 token 下，优先顺序为：任务范围与合同 → 所有必需段落的可用译文 → 数字公式引用保护 → 术语一致 → 关键段落译法说明 → 语言润色。普通段落译法说明由程序自动生成，不占用模型预算；一个 chunk 一次模型写入，多个短 chunk 可在同次请求中合并写入多个文件。预计超预算时先保存部分结果并 finalize，明确缺失 pid，不得删范围伪称全文。

扫描件无文字层时使用环境 OCR 工具与 `pdftoppm`；无 OCR 则提交 `blocked`，不要猜论文内容。双栏串行、公式乱码、图片表格或混合语言无法可靠处理时，渲染相关页进行视觉核对并保留 warning。环境工具缺失是运行问题，材料缺字是输入问题，二者分别记录。

## 四、本地自查

```bash
python3 "$SKILL_DIR/scripts/pipeline.py" selftest --tmp /tmp/translation-selftest
python3 -m unittest discover -s "$SKILL_DIR/tests" -q
```

`examples/` 仅展示接口，使用合成文本，不是正式案例答案。方法细节见 `reference/translation_protocol.md` 与 `reference/verification.md`；异常见 `reference/troubleshooting.md`。

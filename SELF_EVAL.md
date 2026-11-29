# 本地验证记录

验证日期：2026-11-29。全部输入为明确标注的合成文本或合成 PDF；未使用组织方隐藏案例，未生成或声称平台分数。

## 1. 单元与对抗测试

命令：

```bash
python3 -m unittest discover -s tests -q
```

结果：**29 项测试通过**。覆盖：

- 正确合并、合同别名、同名字段扩展和 Schema `properties + required` 并集；
- 跨页断词、跨页边界歧义保留、重复页眉清理、分块不丢单元；
- 超长段落在句子边界拆分并保留 parent hash；
- 漏数字、数值子串 `300 → 1300`、Unicode 负号、单位替换和重复数字次数；
- 缺术语、术语冲突、输入术语表继承；
- 重复／未知段号、显式范围、未译占位、问答缺失与无效证据；
- 合同可选字段缺失、字段类型及 JSON Schema 联合类型错误、`contract_check` 自身作为合同字段；
- 截断输入、`null`／错误类型译文、未译标题的原文复制、`5 s → 5 ms` 单位子串、比较号反转；
- 畸形答案证据、`verify` 对 `partial` 与非 1.0 指标的严格拒绝；
- `locate_quote` 的 NFKC、全角数字、断词和独立页码噪声归一化。

## 2. 内置自检

```bash
python3 scripts/pipeline.py selftest --tmp /tmp/translation-selftest
```

结果：`ok: true`。有效译文为 `complete`，合同别名全部覆盖；负向对照删除 `300 K` 后自动降为 `partial`。

## 3. 文本／OCR 输入端到端

对 `examples/source.txt` 运行 `prepare → 示例译文 → finalize → verify`。结果：3 个翻译单元，`coverage=1.0`、`protected_token_rate=1.0`、`glossary_consistency_rate=1.0`、`contract_coverage=1.0`；问答 quote 定位通过，最终 `ok: true`。

## 4. 真实 PDF 抽取端到端

使用 Matplotlib 生成含英文科学句子的合成 PDF，再由实际 PDF 抽取链处理；抽取器为 `pypdf`（前级 fitz 不可用，成功降级）。结果：2 个翻译单元，7 个保护 token 检查、1 个锁定术语检查和 3 个语义 marker 检查均通过；`coverage=1.0`，四项核心比率均为 1.0，答案证据回链成功，`verify ok: true`。

## 5. 独立审查与修复

经两轮独立代码审查，修复了数值边界／负号／单位／比较号保护、标准 JSON Schema 可选字段与联合类型、危险别名、未译占位与问题覆盖、截断输入、错误 JSON 类型、畸形证据、过度跨页合并及宽松 verify 等假完成路径，并新增相应对抗测试。测试只能证明脚手架行为，不能替代固定案例上的实际翻译质量与基础 Agent 对照增益。

## 6. 已知边界

复杂双栏、图片公式／表格和扫描件仍可能需要 OCR 与视觉核对。语义 marker 是提示词表，不是语义等价证明。合同字段存在及类型正确不保证任务语义适配，因此 `SKILL.md` 要求 Agent 在 `extra.json` 中逐项按原合同提供真实内容。

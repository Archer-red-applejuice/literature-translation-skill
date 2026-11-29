# 核验口径

## 阻塞错误

以下情况使结果不能标为 `complete`：必需 pid 缺失、重复或未知，scope 含无效 pid，chunk JSON 不可解析，必需译文为空，保护 token 缺失或出现次数减少，规范术语未执行且未解决，术语目标冲突，答案无证据／pid 无效／quote 无法定位，以及原始合同字段仍为 null。完全没有可用译文且 prepare 阻塞时为 `blocked`，其余未决情况为 `partial`。

## 警告

语义 marker 失败只说明源句中的否定、条件、让步、因果或 hedging 类别在译文中未命中预设词表。正确译法可能不在词表内，也可能源句存在无需显式复现的结构，因此该检查产生 `review` 而非自动失败。Agent 必须阅读上下文后决定是否修订。

PDF 稀疏页、截断、stdlib 降级、OCR 和版式风险进入 uncertainty。级联抽取前级不可用但后级成功属于 extraction note，不单独把结果降级；最终抽取质量仍需人工检查。

## 指标计算

- coverage：已翻译必需 pid 数／必需 pid 数。
- protected_token_rate：在译文中保留足够出现次数的保护 token 类型数／全部检查 token 类型数。相同数字在原文出现两次时译文只出现一次仍失败。
- glossary_consistency_rate：原文出现规范 source 且译文含 canonical target 的次数／全部锁定术语出现次数。
- answer_quote_rate：经归一化后能在指定 pid 原文定位的 quote 数／已提供 quote 数；未提供证据本身是独立问题。
- contract coverage：非 null 原始合同字段数／原始合同字段数。占位 null 会在 result 中保留，但不计为完成。

## 不能由机器证明的事项

token 保留不等于语义正确，术语统一不等于术语选得恰当，段落数量相等不等于指代正确。最终仍需 Agent 逐段对照，尤其核验数字所属对象、否定范围、条件与因果。验证报告明确区分上述机械观察和人工语义结论。

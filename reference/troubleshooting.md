# 异常处理

| 症状 | 判断与处理 |
|---|---|
| PDF 无文字层／多页稀疏 | 使用环境 OCR；渲染相关页人工核对后生成 UTF-8 分页文本，再走 `--text-file`。无 OCR 时 blocked，不猜测内容。 |
| fitz/pypdf 缺失 | 程序自动降级到 pdftotext，再降级到有限 stdlib 文本算子抽取。后级成功可继续；stdlib 限制需标 uncertainty。 |
| 双栏错序 | 对照原页渲染，必要时使用更合适的抽取器或人工恢复分页文本。禁止按错误顺序静默拼译。 |
| 跨页断词异常 | 检查相邻页 pid。程序只对英文小写续词去连字符；复合词或版式异常应通过 OCR 文本修正并标注。 |
| 图片公式／表格 | 视觉核对；可恢复则保留记号并翻译文字，无法恢复则标待人工确认，不能生成假数值。 |
| chunk 输出 JSON 失败 | 先保存已完成 chunk；只修复格式错误文件，重新 finalize，不重跑 prepare。 |
| 重复或未知 pid | 删除误复制条目，按 manifest 恢复原 pid。不得修改验证器跳过错误。 |
| 保护 token 失败 | 对照该段 `source` 与 `protected_tokens` 恢复数值、单位、公式或引用。 |
| 术语冲突 | 在主术语表确定唯一 target，回查出现 pids 并统一修订。 |
| 合同 coverage 小于 1 | 在 extra.json 顶层补同名字段；无法提供时保留 null、说明原因、状态 partial。 |
| 问答 quote 不通过 | 从该 pid 的 chunk source 重新复制原句，不凭译文回译英文 quote。 |
| 篇幅超预算 | 先保证必需范围和所有已译 chunk 落盘，输出 honest partial 与缺失 pid；不得删除任务范围后声称完成。 |

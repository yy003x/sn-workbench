# Evidence 契约

本契约用于组织调研证据，避免结论脱离来源。

## Evidence 结构

每条 evidence 至少包含：

- `id`：稳定短 ID，例如 `E01`。
- `source_id`：来源 ID。
- `claim`：这条证据支持的具体说法。
- `quote_or_summary`：短摘录或摘要。
- `source_level`：L0-L5。
- `confidence`：high、medium、low。
- `date_context`：来源发布日期、访问日期或适用时间。
- `notes`：限制、冲突或上下文。

## Claim Map

`claim-map.md` 将结论拆成：

- Facts：来源直接支持的事实。
- Inferences：基于多个事实的推断。
- Opinions：来源或作者观点。
- Conflicts：来源之间冲突。
- Unknowns：证据不足或需要后续确认的问题。
- Recommendations：建议和优化方向，必须绑定支撑它的 facts / inferences / conflicts。

关键结论必须引用一个或多个 evidence ID。没有 evidence ID 的内容不能写成事实。
优化建议也必须引用 evidence ID 或明确标注为 Agent 推断；不得把无来源建议写成证据结论。

## 冲突处理

来源冲突时：

1. 比较来源等级。
2. 比较发布时间和适用范围。
3. 优先官方或一手来源。
4. 无法裁定时保留冲突，不强行合并。

## 禁止行为

- 不使用无来源的常识补齐关键结论。
- 不把经验信号写成普遍事实。
- 不把模型推断写成来源结论。
- 不为显得完整而隐藏 unknowns。

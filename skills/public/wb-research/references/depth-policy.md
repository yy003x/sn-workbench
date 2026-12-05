# Research depth policy

`depth` 控制证据预算和完成门禁，不表示模型等级，也不能扩大读取、登录或写入权限。

| depth | 适用场景 | 最小证据门禁 |
| --- | --- | --- |
| `quick` | 单一事实核对、入口发现、初步方向 | 至少 1 个可追溯来源；关键 claim 必须绑定 evidence |
| `standard` | 常规比较、工具选择、设计输入 | 至少 2 个来源；关键事实至少包含 1 个 L1/L2；说明冲突和限制 |
| `deep` | 高影响决策输入、争议问题、跨来源综合 | 至少 3 个来源和 2 个 publisher；主动搜索反证；记录分歧与结论降级 |

## 结论降级

- 没有 evidence 的事实不得进入最终 claim。
- 只有 L3/L4 信号时，最多标为 `low` 或 `medium` confidence，不得写成确定事实。
- 可变事实缺少发布日期或访问日期时必须降级，并明确 `as_of`。
- `deep` 未找到反证不等于反证不存在；在 `limitations` 记录搜索范围。
- 来源冲突未解时保留冲突，confidence 不得为 `high`。

## 结构化结果

需要保存、交接或自动验收时使用 `schemas/research-result.schema.json` 对应的
`wb-research-result/v1`。校验器只检查结构和最低门禁，不替代对来源正文的人工回读。

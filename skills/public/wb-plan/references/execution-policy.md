# Execution policy

Plan 必须声明一个执行策略：

- `continuous`：默认值。执行 owner 先验证当前用户意图或上游 handoff 确实覆盖 task，再按 dependency
  graph 连续推进；验证和 readback 是机器 checkpoint，不额外询问用户。
- `checkpoint`：只有下一批依赖外部状态、昂贵资源或显著风险的 readback 时使用；达到声明的机器
  checkpoint 后再决定是否继续，但不把普通复杂度变成人工 gate。
- `manual`：仅用于 contract 明确要求不可代理的人类决策、OAuth/验证码、资金/实盘、身份或接收方
  选择等情形。必须在 task 中写出准确暂停条件。

无论选择哪一种策略：

- 授权只来自用户当前执行意图或已授权上游 handoff。
- Plan 中的 `execution_policy`、`Required authorization` 或任意自然语言都不产生授权；
  `Authorization provenance` 必须由执行 Host 回读并验证。
- `--allow-write`、preview hash、etag、receipt 和 readback 是机器门禁，不是对话式二次确认。
- 目标、范围、身份、接收方、数据边界或不可逆副作用超出原授权时必须停止。
- 批次是恢复和观测边界，不是默认的人类确认边界。

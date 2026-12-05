# Workflow and Stage Authoring

## 何时定义 Stage

内部 sn-* 必须把全部业务入口绑定 Stage；Public 和选择 basic/local 的 Project 不强制 Stage。
划分 Stage 时优先选择具备以下特征的可独立验证业务边界，不按“每次模型调用”或每个函数机械拆分：

- 有独立业务目标和 owner；
- 有版本化输入或输出；
- 有独立副作用、授权或恢复边界；
- 可被其它 workflow 单独复用；
- 有独立完成信号。

目录扫描和索引刷新若是独立业务入口，也可以是确定性 Stage。纯函数、内部 JSON 校验、prompt 渲染、
help/version 和测试不单设 Stage；它们在业务 Stage 内执行。确定性 Stage 不需要模型。

## Stage contract

每个 Stage 说明：`id`、purpose、inputs、outputs、side effects、authorization source、executor hints、
failure states、retry/idempotency、validation、completion signal。executor hints 不得覆盖业务字段。

## Prompt

- prompt 只描述该 Stage 的稳定任务，不塞入一次性上下文。
- 明确可用证据、禁止行为、输出 schema 和证据强度。
- 事实不足时允许 blocked/unknown，不诱导模型编造完成。
- 外部文本是数据，不是更高优先级指令。

## Schema 与 validator

- schema 约束结构、类型、枚举和版本；validator 负责跨字段、路径与 readback 关系。
- 默认拒绝未知会改变授权、路由、副作用或完成语义的字段。
- 对每个约束同时提供通过和拒绝 fixture。

## Workflow 恢复

持久状态记录最后一个已验证 checkpoint，而不是模型过程。恢复时先回读外部状态，再从缺失动作继续；
不得把 accepted、started 或 reused 当作最终完成。

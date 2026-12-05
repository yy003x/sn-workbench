# Partial Outcome and Recovery Contract

## Recovery states

| `recovery.state` | 使用条件 | 重试规则 |
| --- | --- | --- |
| `not_required` | 仅完整 success | 不重试 |
| `resumable` | 已知 checkpoint，重放剩余步骤安全 | 复用同一 identity，只执行 pending steps |
| `requires_input` | 缺少会改变目标/验收/不可逆动作的用户选择 | 获得输入后从 checkpoint 继续 |
| `requires_external_change` | 权限、服务或外部状态阻断 | readback 条件改变后继续 |
| `unsafe_to_retry` | 已有 side effect 状态未知或缺少幂等保证 | 禁止 mutation，先 reconcile/readback |

## 必填 checkpoint

`partial|failed|blocked|unknown` 必须提供：

- 一个稳定 `checkpoint`，描述最后一个已确认边界；
- `completed_steps[]` 和 `pending_steps[]`，至少一项 pending；
- `next_action`，只描述下一安全动作；
- `readback_before_retry=true|false`；
- 外部写入可能已发生时的 `retry_identity` 或说明无法安全重试。

`success` 必须使用 `not_required`，pending steps 为空，readback-before-retry 为 false。

## Partial side effect

出现 timeout、进程中断、连接断开或 adapter receipt 缺失时，不能依据异常推断写入未发生：

1. 将相关 side effect 标记 `unknown`；
2. `recovery.state=unsafe_to_retry`；
3. 将 readback/reconcile 写成唯一 next action；
4. 在 readback 确认 `not_applied` 前不重放 mutation；
5. 确认已应用后只补 validation/receipt，不重复 mutation。

## Resume receipt

恢复输入应包含旧 `input_identity`、旧 outcome digest、已确认 side-effect identity 和 readback 结果。
恢复完成后生成新 snapshot；adapter 若支持 revision，原子写入新 revision 并回读。没有 revision 能力时，
返回新 outcome 给调用方，不覆盖一个无法确认的旧结果。

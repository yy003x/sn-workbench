# Batch execution 与恢复

批次用于限制故障半径、保留验证证据和恢复执行，不是默认的人类确认点。当前授权覆盖的任务应连续
推进；只有目标、范围、身份、接收方、数据边界或不可逆副作用发生实质变化时才停止取得新授权。

## Progress receipt

复杂多任务执行可以在用户指定路径写 `wb-work-progress/v1`：

- `plan_digest`：当前唯一 Plan 或闭合任务说明的 SHA-256。
- `task_id`：稳定任务 ID。
- `status`：`pending|running|completed|skipped|failed|blocked`。
- `changed_paths`：本任务实际改动的 target-root 相对路径。
- `validation`：命令级 `pass|fail|not_run` 回读。
- `blockers`：失败或阻断的稳定摘要，不复制 secret 或完整日志。

Receipt 不是第二份 Plan，不拥有业务语义，也不允许扩大授权。

## Resume

1. 重新计算 Plan、目标输入和适用规则的 digest。
2. digest 不一致时旧 receipt 失效；Plan 交回 planning owner 做 minimal invalidation；闭合任务说明
   只重新核实受影响事实和原授权，重大决定变化再交 planning owner，不把简单恢复强制升级为 Plan。
3. 只有 `completed` 且 validation 仍能回读的任务可以跳过。
4. `failed|blocked` 只重试失败任务；依赖它的下游保持 `blocked`。
5. 恢复前重新读取 Git status 和 task-owned 文件，发现并发修改时 fail closed。

## 完成

所有必需任务均为 `completed|skipped`，且 `skipped` 有同 digest 的既有完成证据，整体才能为
`success`。存在失败但独立任务已经完成时为 `partial`，不能回滚或重做已验证的独立任务。

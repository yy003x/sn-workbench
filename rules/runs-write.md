# Runs 写入规范

本规范只约束 Workbench 仓内 `runs/`。它保存 manager 与业务流程当前活动所需的控制态、锁、临时事件和写入事务；任务进入终态后按对应 manager 契约清理。Agent Runtime 的 run、session、history、state 与 memory 归 `sn-cli`，位于 `~/.sn/`，不受本仓 active-only 规则替代。

## Skill 写入事务

Data-producing skill 可以通过 `apps.workspace.run_journal` 在写入期间维护临时事务信息：

```text
runs/<project|global>/<skill>/active/<run-id>/meta.json
runs/<project|global>/<skill>/active/<run-id>/events.jsonl
```

`finish()` 必须删除该 transaction 目录。不得在 `runs/` 把 event stream、summary、snapshot、session、resume 或任务摘要保留为审计历史。

## TaskRecord 边界

`sn-finalize` 的 canonical 任务级语义快照只位于 Git 跟踪的 `history/tasks/`；pending 视图直接从 TaskRecord 即时派生，不保存第二份缓存。并发写锁位于 `runs/global/wb-finalize/state/.task-history.lock`，只承担本机运行时协调，不是任务历史或审计数据。TaskRecord 只保存安全脱敏后的当前任务相关用户文本或图片解析内容、skill 的 `why/what/how`、精细结果摘要、便携 Git 证据、必要决策上下文、验证和用户反馈；不得复制 `sn-cli` Session/History、原始图片、代码/diff、Provider transcript 或工具原始日志。

## Workbench Task

Workbench task、API、scheduler 和业务 manager 可以在活动任务目录中保存当前业务状态。它们不得在仓内复制 `sn-cli` Session/History 或 Provider transcript；需要展示会话时通过 `apps/workspace/sn_cli.py` 查询 Runtime owner。

## 禁止项

- append-only 长期事件流。
- terminal run、旧日志、weekly snapshot、last-run 副本或日期归档。
- 用 `current/` 保存已结束任务的快照。
- 把 secret、完整 prompt、原始对话或 provider 凭证写入运行态。
- 把 `history/tasks/` 误写到 `runs/`，或用 TaskRecord 冒充 Runtime Session/History。

## 验证

```bash
.bin/agent_python -m apps.workspace.write_policy doctor --json
.bin/agent_python -m apps.workspace.run_journal doctor --json
```

验证必须确认 Workbench `runs/` 不存在违反对应 manager 契约的终态 run 和无所属进程的活动目录；不得把 `~/.sn` 的持久化 Session/History 误判为仓内残留。

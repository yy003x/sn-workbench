# Runs

`runs/` 只保存 Workbench manager 与业务流程当前活动所需的日志、pid、lock、临时状态和写入事务，默认不进 Git。

- Project 活动态：`runs/<project>/<owner>/`。
- Repo/global 活动态：`runs/global/<owner>/`。
- Skill 写入事务：`runs/<project|global>/<skill>/active/<run-id>/`，`finish()` 后删除。

Agent Runtime 的 run、session、history、state 与 memory 不写本目录，统一由 `sn-cli` 管理在 `~/.sn/`。Workbench 代码只通过 `apps/workspace/sn_cli.py` 调用其 CLI/HTTP 契约，不直接拼接 `~/.sn` 路径。

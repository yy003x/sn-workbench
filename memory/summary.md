# 启动记忆

## 项目状态

司南是 Codex、Claude Code、Pi 和 OpenCode 的本地通用基座，默认作用域为 global。

- 实现统一落 `apps/<id>/`；跨项目平台底座是 `apps/workspace/` 顶层模块（paths、project scope、run journal、write policy 等），根治理面在 `apps/workspace/cli/`。
- 项目事实、knowledge、memory、outputs 写入各项目目录；learning 是 repo-scope。
- `runs/` 只保存活动运行态，任务终态后清理。
- `wb-finalize` 把实质任务的脱敏语义记录写入随仓库 Git 同步的 `history/tasks/`；它不依赖或复制 `sn-cli` Session/History。
- `wb-learning` 是证据复盘、当前候选和受控晋升的统一入口；候选写 `documents/learning/`，TaskRecord candidate link / resolution 仍只由 `wb-finalize` 写入。
- Model Stage 执行策略由 `configs/skills-execution.yaml` 持有；model、provider、reasoning、sandbox、approval 和凭证的 live owner 是 `~/.sn/configs/*.json` 与当前安装的 `sn-cli`。
- 根目录语义以 `README.md`、`apps/workspace/conf/workspace.yaml` 和 root layout validator 为准。

## 当前偏好

- 本地事实优先；不凭印象替代代码、配置和验证结果。
- 工程取向以 `memory/preferences.md` 为事实源：对外简单自然、对内严格确定，由真实需求和验证证据驱动演进。
- runtime/config 问题要追踪原始输入、loader、调用链、live config 和 installed binary；需要“真实命令”时给出最终 argv。
- 规则和 memory 只保留当前可执行约束；变更过程只通过 Git 追溯。
- 写入前看 `git status --short`，不混入无关脏改。
- 远端写入、删除、权限扩大和正式发布必须先确认。
- 任务结果复盘分别看 Agent 判断、用户报告完成度和用户满意度；单条失败不自动晋升长期规则。

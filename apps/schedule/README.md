# Scheduler

本地定时任务 app 壳。Python 实现位于本目录 `apps/schedule/`，Scheduler 只负责触发，执行统一走 `apps.schedule.runner -> apps.workspace.task.service`。

## 配置

- `configs/schedule.yaml`：唯一的人读调度启停配置；顶层 `enabled` 控制全部任务启停，`enabled_projects` 控制生效项目集合，每个任务通过 `project` 声明归属并保留单项 `enabled`。
- `apps/schedule/conf/task-bindings.json`：任务 ID 到 crontab 时间、命令、owner app、timeout、运行依赖和可选 launchd 行为的机器绑定。
- `apps/schedule/conf/schema.json`：人读 Scheduler 配置 schema。

人读 job 只维护 `id`、`project`、`name`、`description`、`enabled`，以及可选 `workdir`、`env`。
机器 binding 维护标准五段 `cron`、`action`、`sources`、执行命令、timeout、owner/skill、
`required_executables` 和 launchd 行为。可选的 stage 元数据包括
`apps_script` + `stages` + `data_contract` + `skill_ref`：schedule 直接触发的
apps script 命令 id、覆盖的 skill stage、数据契约指针与归属 skill；四字段必须
整组声明，`apps_script` 必须等于 task 实际调用的命令 id，且不得与旧的单数
`skill_id` 混用（旧字段保留给未迁移 binding，展示面统一解析为 skill_ref 优先）。
calendar command 可用
`scheduled_date_arg` 注入固定触发日期，并用 `scheduled_date_offset_days`
声明报告日期相对触发日期的整数偏移。声明 `sn-cli` 依赖的任务会把解析后的
绝对路径投影为 `SN_CLI_BIN`；全部任务使用确定性的 Workbench runtime
`PATH`，并固定注入 `WB_MODEL_CALLER=headless` 与
`WB_SCHEDULE_JOB_ID=<job-id>`，让受控 workflow 识别真实 scheduler 调用。
无头失败不自动切换 executor/profile 重放，也不启动交互式 TUI；恢复由 owner 根据 Stage 规则与回读决定。
job 的 `model_stages` 只登记真实业务模型 Stage；doctor 解析部署 profile 的实际 kind 和 command，
检查 profile 及其可执行文件，不按 profile 名称前缀猜测。`required_executables` 保留非模型业务工具。
doctor 在启用任务未加载或上次退出非 0 时
返回失败。

`cron` 格式为 `分 时 日 月 周`：周值 `0` 或 `7` 都是周日，`1-5` 为周一至周五；支持
`*`、逗号列表、范围和步长（如 `*/20`）。为保持 crontab 和 launchd 的一致语义，日和周
不能同时使用受限值。
`project: workbench` 表示全局任务，其他值必须是已登记 project id；
`workdir` 缺省为 `WB_ROOT`，`label`、日志路径和 `WB_PROJECT` 由 loader 生成。

顶层 `enabled: false` 是总硬门禁：daemon 不注册、launchd 不加载、CLI 不 enable/run、reconcile 卸载，runner 在进入 task service 前返回 `skipped`。每个 job 的 `enabled: false` 只关闭该任务。

`enabled_projects` 只能填写已登记且与项目目录同名的项目 id。`project: workbench` 是全局任务，不受项目清单限制；其他任务只有 project id 位于 `enabled_projects` 时才生效。清单为空时不执行任何项目任务。

当前 clean-cut registry 只有（所有 job id 统一使用 `-job` 后缀）：
`lark-context-collect-job`、`lark-daily-report-job`、`lark-weekly-report-job`、
`weekly-governance-job`、`weekly-learning-job`。

当前只启用两个 Workbench 全局任务：`weekly-governance-job` 每周六 02:00 执行
`wb-weekly-governance/repo-data`，`weekly-learning-job` 每周日 04:00 执行同一 workflow 的
`learning` phase。三项飞书任务默认禁用。
`reconcile` 会卸载并移除同一 managed label prefix 下已不在 registry 的旧
plist/service；卸载失败时不会把旧任务清理标记为成功。


## 入口

- `app.json`：scheduler app 元数据和 entrypoint。
- `cmd/scheduler.py`：daemon 启动入口，调用 `apps.schedule.scheduler`。
- `.bin/agent_python -m apps.schedule.cli`：任务列表、只读诊断、launchd 预览、安装、启停和日志。
- `tests/`：scheduler 专属测试。

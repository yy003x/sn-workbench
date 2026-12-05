---
design_id: scheduler
design_type: architecture
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---

# Scheduler 配置分层与精简

## 目标

Scheduler 的人读配置表达任务身份、说明、实际触发时间、动作、数据源、
启用状态和可选运行环境；执行命令及 launchd 元数据由机器绑定和代码默认值提供。

## 配置边界

| 资产 | 位置 | 内容 |
| --- | --- | --- |
| 人读配置 | `configs/schedule.yaml` | 全部 `jobs` |
| 本机作用域 | process env / 根 `.env` 的 `WB_SCHEDULE_SCOPE` | 当前机器生效的 project id，多个值使用英文逗号分隔 |
| 机器执行绑定 | `apps/schedule/conf/task-bindings.json` | 任务 ID 到 `owner_app`、可选 `skill_id`、`task`、日期注入/偏移和可选 launchd 行为 |
| 人读配置 schema | `apps/schedule/conf/schema.json` | job、schedule、action 和 sources 字段约束 |

`schedule` manager 是唯一 loader。process env 优先于根 `.env`；变量缺失或为空时不启用任何项目任务。show 和 doctor 输出实际 YAML source、`WB_SCHEDULE_SCOPE` source、机器绑定 source 及其 fingerprint。

## 人读任务协议

每个 job 只允许：

- 必填：`id`、`project`、`name`、`description`、`enabled`、`schedule`、`action`、`sources`。
- 可选：`workdir`、`env`。
- `project` 取值为 `workbench` 或已登记 project id。
- `workdir` 缺省为 `WB_ROOT`；相对路径按 `WB_ROOT` 解析。
- `env` 缺省为空，只允许字符串键值且不得保存 secret；project task 的
  `WB_PROJECT` 由 loader 注入，runner 为每个 command task 注入
  `WB_SCHEDULE_JOB_ID=<job-id>` 作为 scheduler 来源门禁。
- `schedule.summary` 是人读说明，`schedule.type/seconds/entries` 是实际触发事实；
  renderer、daemon 与 launchd 均读取这一份结构化配置。
- `action.target` 必须与机器 binding 的 `skill_id`（缺省时为 `owner_app`）一致，
  `action.operation` 是稳定的人读动作标识，不复制命令参数。
- `sources` 是任务输入数据源清单；每项使用稳定 `id`，并且只声明一个
  `path` 或 `config` 引用。下游 owner 的内部逻辑目录仍由下游配置处理。

## 人读触发协议

- `schedule.type: interval` 必须提供正整数 `seconds`，不得提供 `entries`。
- `schedule.type: calendar` 必须提供非空 `entries`，不得提供 `seconds`；entry
  只允许 `month`、`day`、`weekday`、`hour`、`minute`。
- 机器 binding 禁止再声明 `trigger`，避免实际时间出现双事实源。

## 归属与派生

- `project: workbench` 的 job 不受 `WB_SCHEDULE_SCOPE` 影响。
- 其他 job 只有 `project` 位于 `WB_SCHEDULE_SCOPE` 时才 active。
- `WB_SCHEDULE_SCOPE` 只允许已登记 project id，未知值或重复值使 validation 失败。
- 每个 job ID 必须存在唯一机器绑定；未使用或缺失的绑定使 validation 失败。
- `label` 由固定前缀和任务 ID 生成；stdout/stderr 路径由 scope 和任务 ID 生成。

## 执行门禁

任务仅在 `enabled: true` 且 scope active 时 runnable：

- daemon 只注册 runnable job，并在每次触发前重载当前配置；
- launchd enable/run 对 non-runnable job 返回 `skip`；
- CLI enable/run 不绕过门禁；
- reconcile enable runnable job，并 disable 其他 job；
- runner 在进入 `wb.task.service` 前再次检查门禁，因此已加载的旧 plist 也不能执行 disabled 或 inactive task。

## 当前任务集合

当前 registry clean-cut 为 6 个任务：

| ID | Scope | 触发 |
| --- | --- | --- |
| `lark-context-collect` | `baigong` | 每小时 `00/20/40` 分 |
| `lark-daily-report` | `baigong` | 每天 `10:00`，报告日期为前一日 |
| `lark-weekly-report` | `baigong` | 周五、周六 `15:00`，workflow 按大小周判定 due |
| `wb-lifecycle` | `workbench` | 每月 1 日 `01:00` |
| `wb-governance-review` | `workbench` | 每周一 `04:00` |
| `shuheng-media-ingest` | `shuheng` | 每天 `02:00` |

旧 `daily-report`、`weekly-report`、`lark-weekly-maintenance`、项目级 GC/archive、
`daily-scan`、`wb-learning-review` 和 `media-ingest` 不保留 binding 或 alias。
`reconcile` 会扫描受当前 label prefix 管理但 registry 已不存在的 plist/loaded
service，先 `bootout` 再移除；卸载失败时 fail closed，不继续把旧任务视为成功
清理。

## Readback 与验证

- `list` 默认显示 workbench 全局任务及 `WB_SCHEDULE_SCOPE` 命中的项目任务；`--all-projects` 只扩展查看/管理范围，不绕过运行门禁。
- `show` 展示人读 `schedule/action/sources`，并在 `resolved` 中展开任务绑定、
  scope、workdir、日志路径和 runner command。
- `doctor` 校验配置、绑定、`WB_SCHEDULE_SCOPE`、launchd 加载态和最后退出状态。
- `apps/schedule/tests/test_task_integration.py` 覆盖任务执行契约、scope、inactive project、disabled hard gate、reconcile 和 API readback。

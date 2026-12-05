---
design_id: workbench-scheduled-automation
design_type: architecture
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-17
notes: 2026-08-17 lark skill 域拆分——lark-workflow 退役,拆为 lark-docs/lark-meeting/lark-im/lark-data/lark-report-flow(场景组合),lark 为 manager 域 internal 注册;正文已同步当前事实,残余 lark-workflow 字样仅为历史落点(outputs/runs 零迁移)或沿革审计引用。
---

# Workbench 定时自动化重构

## 结论

Workbench 定时任务收敛为 6 个稳定任务，形成三条相互隔离的自动化链：

```text
Lark 原始证据
  -> lark-context-collect
  -> lark-daily-report: day.md + summary.md + source-manifest.json
  -> lark-weekly-report: week.md + 下周 workweek state

repo / project 的 runs / outputs / history / knowledge / archive / tracked facts
  -> wb-lifecycle
  -> inventory observation / owner handoff
  -> 仅显式 producer adapter: archive + manifest + quarantine

repo 学习源 / TaskRecord / scheduler / skill outputs / user feedback
  -> wb-governance-review
  -> governance report + pending learning candidate
  -> 人工批准且允许 auto_apply
  -> target owner apply + validation + readback
```

`configs/schedule.yaml` 继续只声明任务身份、scope、触发、动作和任务级来源；
命令绑定保留在 `apps/schedule/conf/task-bindings.json`。新增
`configs/lark-report.yaml` 作为日报、每日摘要和周报的人工配置唯一事实源，
新增 `configs/lifecycle.yaml` 作为 repo 数据生命周期策略唯一事实源。

本契约定义当前六个定时任务的拓扑、owner、数据流、状态和安全边界。
Scheduler、Lark 报告链、数据生命周期和治理复盘必须共同遵守本文及各自领域
contract；任务 ID、binding、launchd label 和数据源不提供 alias 或双写面。

## 目标与非目标

### 目标

- 将定时自动化固定为 6 个 canonical task，避免重复采集、重复维护和项目级
  GC 分叉。
- 让 Lark 报告形成稳定单向数据流：实时证据只进入日报，周报只读取日报和
  每日摘要。
- 用日报 source manifest、自然语言每日摘要和周报 cursor 保证跨大小周统计
  完整、可去重、可恢复。
- 将知识库 GC、项目历史归档和未来普通数据清理统一为 repo 级数据生命周期
  owner。
- 将 repo health、任务/产物使用情况和 skill 结果复盘统一为每周治理任务，
  并复用现有 `wb-learning` candidate、确认和 owner promotion 契约。
- 保持 `enabled`、project scope、launchd reconcile、disabled/inactive hard gate
  和 doctor readback 语义不变。

### 非目标

- 不在定时任务中自动发布日报或周报到飞书。
- 不修改飞书远端工作日日历；只读取并更新本地 workweek state。
- 不在生命周期任务中无确认地物理删除源数据。
- 不让 scheduler 或模型代替用户批准 learning candidate。
- 不让 `wb-governance-review` 成为可以直接写任意 rule、skill、memory、config
  的超级 owner。
- 不扩展书衡媒体入库的业务行为、批量大小或数据模型。
- 任务 ID、launchd label、配置字段和 source 只保留当前 canonical 形式，
  不提供双写兼容层。

## 设计

### 1. 最终任务集合

所有时间使用 `Asia/Shanghai`。`project: workbench` 表示 repo 全局任务；
其他 project task 继续受 `WB_SCHEDULE_SCOPE` hard gate 控制。

| ID | project | schedule | action target / operation | 职责 |
| --- | --- | --- | --- | --- |
| `lark-context-collect` | `baigong` | 每小时 `:00/:20/:40` | `lark / context-collect` | 采集日报原始证据并按 due policy 刷新置顶群 |
| `lark-daily-report` | `baigong` | 每天 `10:00`，汇总前一日 | `lark / daily-report` | 生成完整日报、自然语言每日摘要和来源准入 manifest，成功后向 owner 私聊发送每日摘要 |
| `lark-weekly-report` | `baigong` | 大周周五、小周周六 `15:00` | `lark / weekly-report` | 只基于日报产物生成周报，并刷新当前周与下一周状态 |
| `wb-lifecycle` | `workbench` | 每月 1 日 `01:00` | `workspace / lifecycle` | 盘点整个 repo 与登记项目，只对显式 producer adapter 执行可恢复归档 |
| `wb-governance-review` | `workbench` | 每周一 `04:00` | `wb-learning / governance-review` | 由学习 owner 复盘 repo 学习源，生成报告、lifecycle handoff 与受控候选 |
| `shuheng-media-ingest` | `shuheng` | 每天 `02:00` | `kb-runtime / ingest` | 保留现有书衡媒体 inbox 入库行为 |

所有 job 仍显式提供 `enabled: true|false`。任务只有在 `enabled: true` 且
project scope active 时才 runnable；两个 workbench 全局任务始终 active。

### 2. `lark-context-collect`

#### 2.1 输入与输出

- 输入：飞书私聊、配置群、置顶群、工作日日程，以及消息和日程中可访问的
  关联文档。
- 输出根保持在
  `baigong/outputs/lark-workflow/context/<report-date>/`。
- 输出至少保留安全消息记录、标准化日程和 `context-manifest.json`；关联文档
  正文与展示资产统一复用 `baigong/outputs/lark-workflow/docs/`，不可变内容版本
  写入 `baigong/outputs/lark-workflow/doc-state/versions/`。
- 当日 `context-manifest.json` 是日期级关联文档唯一清单，内联保存
  `document_id`、title、共享 Markdown 路径、不可变版本路径、content hash、
  revision 和读取状态；不再新增日期级 `documents.json` 或 `docs/` 副本。
- 同一 URL 在每个报告日首次出现时强制刷新，随后在当天复用共享缓存；内容未
  变化时不新增版本，内容变化时写新版本并由当天 manifest 固定引用。
- 不得把凭据或不可访问文档正文写入结果。已有日期级文档目录原位保留，后续只
  由数据生命周期任务归档或清理；新采集不得继续写旧结构。
- 该任务只为日报提供证据，不能成为周报的直接 source。

#### 2.2 置顶群刷新

- Scheduler 使用三个 calendar entry：`minute: 0`、`minute: 20`、
  `minute: 40`，不再使用相对加载时间的 `StartInterval` 作为触发事实。
- `:00` 运行刷新一次置顶群列表；`:20/:40` 读取最近成功列表。
- 不保存“已运行三次”计数器。`run_at_load` 仍保留，但是否刷新由 wall clock
  和持久状态判断。
- 以下任一条件成立时补偿刷新：
  - 当前分钟为 `00`；
  - `last_success_at` 距当前已满 60 分钟；
  - 状态为 `stale`；
  - 当前 state 缺失。
- 刷新失败时保留上次成功列表并标记 `stale`，不得用普通群列表推断置顶群；
  其余可用上下文继续采集，并在 manifest 中记录 coverage warning。
- 置顶群状态继续写
  `runs/baigong/lark-workflow/state/current/pinned-groups.json`，新增
  `last_attempt_at`、`last_success_at`、`next_due_at` 和 `status` readback。

### 3. `lark-daily-report`

#### 3.1 日期与幂等

- Scheduler 在每天 `10:00` 触发时固定 `scheduled_at`，并以
  `scheduled_date_offset_days=-1` 注入前一日 `report_date`；workflow 全程使用
  这一日期，不能在模型调用或重试时重新取系统日期。
- 同一 `project_id + report_date` 默认只允许一个成功结果；重复触发返回
  `already_done`。人工 `--force` 仍必须显式提供。
- 目标报告日期的 context manifest 必须覆盖当日最后一次正常 `23:40` 采集并
  通过日期、schema 和 hash 校验；不能用执行日 10:00 的新数据补齐前一日。
- Scheduler 注入 `WB_SCHEDULE_JOB_ID=lark-daily-report`，机器 binding 显式
  传入 `--notify-summary`，两者同时满足才允许真实发送。三份日报产物同事务
  成功并回读后，只向 owner 私聊发送 `summary.md`；不自动创建 Feishu 日报文档。
  同一报告日期和摘要 hash 已发送时幂等跳过，通知失败保留本地产物并返回非零。

#### 3.2 人工配置

新增 `configs/lark-report.yaml`，不提供 `configs/local/lark-report.yaml`。
报告目标等本机私有对象继续由 `configs/lark.yaml` /
`configs/local/lark.yaml` 管理，secret 继续只写 `.env`。

该文件至少包含：

```yaml
daily:
  output_root: $PROJECT_OUTPUTS/lark-report/daily
  sources:
    - id: lark-context
      type: files
      enabled: true
      paths:
        - $PROJECT_OUTPUTS/lark-workflow/context/{report_date}/context-manifest.json
        - $PROJECT_OUTPUTS/lark-workflow/context/{report_date}/messages.jsonl
        - $PROJECT_OUTPUTS/lark-workflow/context/{report_date}/calendar/*.normalized.json
      on_missing: fail
    - id: project-task-records
      type: task_records
      enabled: true
      paths:
        - $AGENT_ROOT/history/tasks/{project_id}/{report_date}/task-*.json
      max_files: 80
      per_file_limit: 5000
      on_missing: warn
    - id: global-task-records
      type: task_records
      enabled: true
      paths:
        - $AGENT_ROOT/history/tasks/global/{report_date}/task-*.json
      max_files: 80
      per_file_limit: 5000
      on_missing: warn
    - id: legacy-task-history
      type: files
      enabled: true
      paths:
        - ~/.mozi/history/task-session/{year}/{month}/{date_compact}*/handoff.json
        - ~/.mozi/history/task-session/{year}/{month}/{date_compact}*/final-response.md
        - ~/.mozi/history/task-history/{year}/{month}/{date_compact}*
      max_files: 80
      per_file_limit: 5000
      on_missing: warn
weekly:
  output_root: $PROJECT_OUTPUTS/lark-report/weekly
  sources:
    reports:
      pattern: $PROJECT_OUTPUTS/lark-report/daily/{date}/day.md
      on_missing: fail
    summaries:
      pattern: $PROJECT_OUTPUTS/lark-report/daily/{date}/summary.md
      on_missing: fail
  instructions:
    - id: current-okr
      path: $AGENT_ROOT/apps/lark/conf/report/yangyang-okr-2026-07-08.md
    - id: weekly-format
      path: $AGENT_ROOT/apps/lark/conf/report/weekly-report-format.md
    - id: weekly-rule
      path: $AGENT_ROOT/apps/lark/conf/report/weekly-report-rule.md
  bootstrap:
    last_successful_report_end: '2026-07-24'
```

以上清单覆盖当前已登记的 Lark context、项目/全局 TaskRecord、Mozi
`handoff.json` / `final-response.md` / task history，以及现行周报 OKR、格式和
规则目录；实施迁移时必须按本表落入新配置，不能用空占位替代。TaskRecord
adapter 只读取 canonical 脱敏记录；legacy adapter 只读取这里显式列出的安全
handoff/结果文件，不得扩大为原始 sn-cli/Codex transcript 扫描。

`day.md`、`summary.md` 和 `source-manifest.json` 是机器固定文件名，不属于人工
选项，不写入 `configs/lark-report.yaml`。关联文档由 context adapter 只按当天
`context-manifest.json` 的内联文档条目读取，并校验版本路径与 content hash；
不得递归扫描共享文档池或历史日期 `docs/`。

人可以增加 loader 已登记的 source adapter；未知 `type`、重复 `id`、越过
allowlist 的路径或 source/output 自引用必须 fail closed。模型、profile、
schedule、命令、secret 和 launchd 字段不得写入该文件。
日报和周报是否运行只读取 `configs/schedule.yaml#jobs[*].enabled` 与 project
scope；`configs/lark-report.yaml` 不提供第二套 task enable 开关。

#### 3.3 输出契约

每个日期目录只把稳定交付物写入 outputs：

```text
baigong/outputs/lark-report/daily/YYYY-MM-DD/
  day.md
  summary.md
  source-manifest.json
```

模型 prompt、拼接后的原始上下文和活动事务写
`runs/baigong/lark-report/active/<run-id>/`，结束后按 run contract 清理；
不得把原始 Provider transcript 复制到 outputs。

`summary.md` 使用固定自然语言结构：

```markdown
# 每日工作摘要

## 工作结果

- [当日形成的结果与影响]

## 关键协作与决策

- [关键协作结论、决策及影响]

## 风险与后续

- [实质风险或承接动作]
```

- 摘要基于全部 admitted sources 和最终 `day.md` 再提炼，不得机械拆分日报行；
  它需要独立保留周报所需的结果、决策、风险和跨日承接。
- 摘要正文不写日期、生成时间、fact ID、hash、路径、confidence 或
  `weekly_rollup`。没有有效内容时保留固定标题并写 `- 无`。
- `source-manifest.json` 承担机器元数据，至少记录 report date、每个
  source/artifact 的读取状态、相对路径、sha256、字符数、mtime、截断状态、
  warning 和 blocking error。
- 所有启用来源必须独立 admission。总量超限时按 source/artifact 保留覆盖并在
  manifest 标记截断，禁止对最终拼接文本统一切片而静默丢失后置来源。
- `sn-cli session list` 失败不能阻断 canonical TaskRecord 的独立读取；每个来源
  继续按自己的 `on_missing` 执行。
- `day.md`、`summary.md` 与 `source-manifest.json` 必须在同一事务中生成并通过
  readback；任一失败都不能把该日期标记为成功。
- 这是 clean-cut 协议：日报和周报不长期双写或双读 `daily-summary.json`。已有
  JSON 可在启用前一次性转换为 `summary.md`，旧文件留待 lifecycle 处理。
- Scheduler binding 不传 `--confirmed`；日报只生成本地结果和 preview state，
  不创建飞书文档、不通知用户。

### 4. `lark-weekly-report`

#### 4.1 大小周状态

`lark-weekly-maintenance` 的逻辑并入周报 workflow。每次周五或周六触发时：

1. 读取飞书工作日日历并刷新当前周、下一周两个 local state。
2. 按当前周状态判断当天是否为周报日；非 due 日只更新状态并返回 `skipped`。
3. due 时解析周报时间范围并生成 preview。

状态按 week key 保存，避免单个 `current/workweek.json` 被覆盖：

```text
runs/baigong/lark-workflow/state/workweeks/YYYY-Www.json
```

最小协议 `lark-workweek.v2`：

```json
{
  "schema_version": "lark-workweek.v2",
  "week_key": "YYYY-Www",
  "week_type": "big|small",
  "report_date": "YYYY-MM-DD",
  "status": "success|stale|failed",
  "calendar_ref": "workspace-relative-path",
  "refreshed_at": "ISO-8601"
}
```

工作日日历缺失、不可访问或状态不可判定时不得猜测大小周；本次报告生成
fail closed。状态刷新只读取飞书，不修改远端日历。

#### 4.2 周报范围与来源

- 周报区间固定为：
  `(last_successful_report_end, last_completed_daily_date]`。
- 日报在每天 10:00 生成前一日内容，而周报在周五/周六 15:00 执行，因此
  `last_completed_daily_date = min(configured_report_date, execution_date - 1 day)`；
  周报执行日的日报进入下一周期，不能用未完成的当日实时数据补齐。
- 首次迁移时从 `configs/lark-report.yaml#weekly.bootstrap` 读取
  `last_successful_report_end`。当前唯一成功周报在 `2026-07-24` 执行且正文
  截止 `2026-07-24`，因此 clean-cut bootstrap 固定为该日期；启用新周报前，
  必须为区间内应有报告的工作日补齐 `day.md` 与 `summary.md`。补不齐
  时阻断启用，不缩短区间、不默认取自然周。
- 区间内只允许读取 `day.md` 和 `summary.md`。飞书消息、日程、
  关联文档、TaskRecord、legacy history 和其它实时 source 都不得进入周报
  source bundle；日报 `source-manifest.json` 也只用于日报准入审计，不是周报
  事实 source。
- `weekly.instructions` 只提供当前 OKR、格式和生成规则，是静态生成约束，
  不属于周报事实 source；不得把实时证据伪装成 instruction 绕过上述限制。
- 先按日期和内容 hash 去重，再用每日摘要建立结果/决策/风险索引，并用
  `day.md` 补充已经成稿的上下文；不得回读日报原始 evidence。
- 任一日期同时缺少 report 和 summary 时按 `on_missing: fail` 阻断；
  允许的非工作日缺口必须由 workweek/calendar state 解释。

周报输出继续位于：

```text
baigong/outputs/lark-report/weekly/<period-key>/week.md
```

Scheduler binding 不传 `--confirmed`，因此只生成本地 preview。

#### 4.3 Cursor

成功生成并通过 readback 后，原子更新：

```text
runs/baigong/lark-report/state/current/weekly-cursor.json
```

协议 `lark-weekly-cursor.v1` 至少包含：

```json
{
  "schema_version": "lark-weekly-cursor.v1",
  "project_id": "baigong",
  "last_successful_report_end": "YYYY-MM-DD",
  "last_period_key": "YYYY-MM-DD_YYYY-MM-DD",
  "report_ref": "workspace-relative-path",
  "summary_fingerprints": ["sha256:..."],
  "updated_at": "ISO-8601"
}
```

报告失败、schema 失败、preview 校验失败或远端状态刷新失败时不得推进
cursor。cursor 截止到最后一个已完成日报日；执行日日报在下一周期只消费一次。
周五已成功生成后，周六重复触发必须通过 cursor/period gate 返回
`already_done`。

### 5. `wb-lifecycle`

#### 5.1 定位、Skill 与 Owner

`wb-lifecycle` 是 Agent 自我清理的唯一 owner，人读名称是“Workbench
Repo 瘦身”。它同时是根级 global Skill 和 workspace owner 的全局定时任务，
扫描整个 repo 与 project registry 中所有已登记项目，不读取
`WB_SCHEDULE_SCOPE` 作为数据范围。Scheduler binding 固定为：

```yaml
owner_app: workspace
skill_id: wb-lifecycle
```

Skill 负责 `resolve -> scan -> plan -> apply? -> readback -> result` 的工作流、
人工 preview/apply/restore/status 入口和跨 owner 编排；确定性的 inventory、
cursor、archive、manifest、quarantine 和 restore 由 workspace runtime 执行。
当前 domain/action 矩阵：

| Domain | Scope | Action |
| --- | --- | --- |
| `producer_outputs` | project | `archive`；唯一 scheduled 可恢复归档域 |
| `registered_outputs`、`knowledge_sources`、`knowledge_derived`、`stale_runs` | project | `candidate_only` |
| `project_facts` | project | `inventory_only`；项目 Git tracked 当前事实 |
| `repo_runs`、`task_history`、`governance_reports`、`lifecycle_reports`、`repo_outputs`、`archive_state`、`knowledge_cache`、`repo_rebuildable` | repo/global | `candidate_only` |
| `repo_facts` | repo/global | `inventory_only`；Git tracked 当前事实绝不形成 action |

candidate/handoff 仍由对应 producer、knowledge、run、`wb-finalize`、`wb-learning`
或 repository owner 复核。当前 `kb-runtime gc` 没有按精确候选 path/window
执行的能力，因此 `knowledge_derived` 不登记 scheduled owner cleanup adapter。

`wb-repo` 和模型只能补充只读解释，不是数据移动或删除的授权来源。

#### 5.2 周期与 Cursor

每个 `project + domain` 或 `global + repo-domain` 独立维护 cursor：

```text
window_start = previous_successful_cursor.window_end
window_end   = frozen scheduled_at
```

- 每次对 allowlist 中的管理根生成完整 inventory，并与上一份 inventory
  manifest 比较；周期窗口只限定活动、修改、消费和引用证据，不把 filesystem
  discovery 限制为增量文件。
- 错过执行时，下一次窗口自然扩大；retry 复用同一 `window_end`。
- 只有该 project/domain 的 plan、apply 和 readback 全部成功才推进 cursor；
  其它成功 domain 独立推进，总任务返回 `partial`。
- 第一次没有 cursor 时只生成 baseline、inventory 和 preview，不自动归档。
  用户可对该精确 plan 单独确认后人工 apply；下一次 scheduled run 才按周期
  自动执行已允许动作。
- Cursor 中的 `config_fingerprint` 与当前 policy/machine config 不一致时，
  该 domain 强制重新 baseline，不能沿用旧 cooldown 自动执行动作。

最小 cursor 协议为 `wb-lifecycle-cursor.v1`：

```json
{
  "schema_version": "wb-lifecycle-cursor.v1",
  "project_id": "baigong",
  "domain": "producer_outputs",
  "window_start": "ISO-8601|null",
  "window_end": "ISO-8601",
  "inventory_ref": "workspace-relative-path",
  "result_ref": "workspace-relative-path",
  "config_fingerprint": "sha256",
  "updated_at": "ISO-8601"
}
```

Fingerprint 覆盖 lifecycle human/machine policy、`configs/skills.yaml`、project
registry 和 adapter 引用配置；任一 source/consumer contract 变化都会使旧 plan
失效并触发安全 rebaseline。

#### 5.3 人工配置与初始范围

`configs/lifecycle.yaml` 只保留人会调整的 domain 开关和统一资格门禁：

```yaml
eligibility:
  cooldown_cycles: 1

domains:
  producer_outputs:
    enabled: true
  registered_outputs:
    enabled: true
  knowledge_sources:
    enabled: true
  knowledge_derived:
    enabled: true
  stale_runs:
    enabled: true
  project_facts:
    enabled: true
  repo_runs:
    enabled: true
  task_history:
    enabled: true
  governance_reports:
    enabled: true
  lifecycle_reports:
    enabled: true
  repo_outputs:
    enabled: true
  archive_state:
    enabled: true
  knowledge_cache:
    enabled: true
  repo_rebuildable:
    enabled: true
  repo_facts:
    enabled: true
```

`projects: registered`、archive root、domain scope/source/action、tar/checksum、
quarantine 与物理删除确认门禁全部位于
`apps/workspace/conf/lifecycle.yaml`，旧人读字段直接校验失败。所有 source
必须由 repo root、project registry、`configs/skills.yaml` 的 producer data
root 或 owner manager 解析，不能让人读配置登记任意路径。

- 源码、配置、rules、memory、documents 与其它 Git tracked 当前事实只做
  `inventory_only`，绝不成为 archive/delete/handoff action；
- `.cache/knowledge` 进入 `knowledge_cache/candidate_only`，由 knowledge
  owner 复核；其它 repo-local cache、`.venv`、`ui/node_modules` 和 `ui/dist`
  进入 `repo_rebuildable/candidate_only`，由 workspace owner 复核；
- 非自动执行域只持久化 aggregate inventory，不保存逐文件月度 snapshot；
- 单个 partition 最多枚举 250,000 个 filesystem entry，超限后截断并保持
  blocker，不把不完整 inventory 当作清理依据；
- `history/tasks/` 只扫描 JSON metadata 并交给 `wb-finalize` 判断；
- 活动 run、`state/current/pending/partial`、锁、临时文件、symlink、外部路径、
  未知 owner 和未登记目录永久排除；
- 任一可操作父分区包含受保护 descendant 时，整个父分区保持 `keep`。

默认归档根为 `$WB_ROOT/archives/<project>/<domain>/<period>/`，它位于各 project
活动目录之外，必须登记到 root layout、加入 ignore，并从所有 lifecycle source
排除。未来可以显式配置外部 `WB_ARCHIVE_ROOT`，但不属于首期。

固定 domain adapter、tar/checksum 算法、锁、事务、schema 和安全下限属于
`apps/workspace/conf/` 与 `apps/workspace/` 顶层模块，不写入人读 YAML。

#### 5.4 候选与自动动作

候选至少满足：

- producer/result 已完成且不是 active、partial 或 pending；
- 已冷却一个完整执行周期；
- 当前配置、contract 和下游 source 没有直接引用；
- 本周期没有 TaskRecord artifact ref、scheduler consumer 或 producer
  readback 等强使用证据；
- 存在稳定替代产物，或 owner 明确证明数据可重建；
- target owner 唯一，路径未 dirty、未越界且 restore 不会覆盖现存文件。

`wb-learning` 可以生成 `lifecycle_handoff`，lifecycle 内部也可标记
`candidate_unused`，但两者都不能改变 eligibility、owner gate 或执行动作。
未发现消费者只能生成候选，不能单独触发归档。

Scheduled run 允许：

- 自动压缩归档满足全部门禁的 `producer_outputs`；
- 对普通 outputs、knowledge、runs、history、治理报告和 archive 状态只生成
  candidate/handoff；
- 对 Git tracked repo facts 只生成 inventory observation。

未来 owner cleanup 必须接收精确候选 path/window、实现真实 age/状态 gate，并
提供非交互 apply + readback，不能用全项目宽泛命令代替 plan。

#### 5.5 两阶段归档与清理

每月 1 日 01:00 对已过首次 baseline 的 domain：

1. 生成 inventory、使用证据和精确 plan。
2. 生成 archive 和逐文件 manifest。
3. 完整校验 archive 成员、size 和 checksum。
4. 将原目录原子移动到 `$WB_ROOT/archives/.quarantine/<run-id>/...`。
5. 再次回读 archive，并写 restore metadata、before/after file count 和 size。
6. 推进成功 domain cursor，生成 cleanup plan。
7. 不物理删除 quarantine。

任一项目失败不允许把该项目标记成功；其它项目是否继续由 per-project
和 per-domain transaction 隔离，但总任务返回 `partial`。外部路径、
symlink escape、
archive/source 嵌套、manifest 不一致、目标已存在或磁盘空间不足时停止对应
事务并恢复已移动源。

两阶段成功口径：

- scheduled run 完成后，只计算活动目录、文件数量和当前性瘦身；
- 磁盘空间减少只有在用户对精确 cleanup plan 单独确认并删除对应 quarantine
  后才计入；
- `cooldown_cycles: 1` 是归档前候选冷却期，不是 quarantine 自动删除期限。

物理删除必须来自单独、明确批准的 cleanup plan，并由显式人工命令执行；还须
满足：

- archive 和 manifest 可回读；
- quarantine 当前文件集、相对路径、size 与 SHA 和 manifest 完全一致；
- target owner 和 project scope 唯一；
- 没有任务使用该 source；
- 当前用户明确批准删除目标；
- 删除结果可审计但不复制原始数据。

restore 必须显式指定 project、domain 和 period，原子恢复到原路径；目标已存在
时 fail closed。删除门禁不能被 scheduler、model 或 `enabled: true` 弱化。

### 6. `wb-governance-review`

#### 6.1 输入

每周一 04:00 读取最近 7 天的：

- canonical TaskRecord 和 learning resolution；
- 当前 contracts、rules、skills、configs metadata；
- scheduler 任务状态与日志 metadata、validation/doctor 摘要；
- `configs/skills.yaml` 声明的稳定 outputs inventory 与使用证据；
- lifecycle reports、repo/project insights、memory 与 project knowledge
  index/manifest/metadata 统计；
- TaskRecord 中的用户反馈、路由纠正和验证结果。

不读取 secret、原始 Provider transcript、完整会话、任意 home 目录或未登记
输出根。

`wb-governance-review` 由 `wb-learning` 编排，但不复制其它 owner 的实现：
repo health 通过 `wb-repo` 的只读入口获取，scheduler 状态通过 schedule
manager 获取，TaskRecord/resolution 通过 `wb-finalize` 获取，skill output
只通过 `configs/skills.yaml` 登记根读取。顶层 symlink、仓库外路径、
`configs/local` 与敏感命名配置 fail closed；metadata 遍历有文件数与 entry
预算。任何晋升仍交给目标 owner apply 和 readback。

#### 6.2 判断协议

治理报告至少覆盖：

| 类别 | 判断点 |
| --- | --- |
| Repo 健康 | schema/config 漂移、任务 loaded/active/healthy、验证失败、owner/scope 违规、敏感信息、无主数据、异常增长 |
| 任务效果 | 成功率、重复失败、重试与超时、频率是否匹配实际需要、输出是否存在稳定消费者 |
| 产物使用 | 下游配置引用、TaskRecord artifact ref、实际消费时间、过期/重复/孤儿候选 |
| Skill 质量 | 路由 owner、输出契约、用户重复纠正、结果复用、Model Stage/profile 失败、重复人工补救 |
| 学习价值 | 是否满足重复信号门槛、可迁移部分、不应迁移部分、目标资产、影响范围和验证方式 |

近期无强引用标记为 `usage_observation`；超过窗口且无强引用标记为
`lifecycle_handoff`。二者都不是删除授权，后者必须由 `wb-lifecycle`
重新执行 cursor、cooldown、consumer、owner 和恢复门禁。Lifecycle 内部
`candidate_unused` 仅是自己的候选分类，不属于 learning candidate。

稳定输出：

```text
outputs/wb-governance-review/YYYY-Www/report.md
documents/learning/candidate.*.md
```

报告是当前交付物，不成为长期事实；candidate 继续遵守 current-only 生命周期。

#### 6.3 自动晋升

本任务可以处理已经人工批准的 candidate，但必须同时满足：

- `confirmation.status == approved`；
- 批准记录显式包含 `auto_apply: true` 和精确 scope；
- target registry 能解析唯一 owner；
- target 文件没有冲突性 pre-existing dirty change；
- candidate/evidence 不含敏感信息；
- owner 提供非交互 apply、validation 和 readback；
- 不涉及远端写入、权限扩大、物理删除或 Git commit/push。

处理流程固定为：

```text
approved candidate
  -> promotion plan
  -> target owner apply
  -> owner validation/readback
  -> TaskRecord resolution
  -> candidate delete
```

`memory`/`insight` 继续由 `wb-learning` 受限 writer 处理，`rule` 交给
`wb-rules`，`skill/template` 交给 `wb-create-skill`，`script/code/config`
交给 `wb-work`，`knowledge` 交给 knowledge manager。没有安全的非交互 owner
入口时保留 candidate 并输出 handoff，不得自行改文件。验证失败时回滚本次
owner transaction、保留 candidate、记录失败原因；不得自动提交 Git。

### 7. `shuheng-media-ingest`

- Scheduler job ID 固定为 `shuheng-media-ingest`，使用同名生成 label。
- binding 继续执行书衡 `knowledge/inbox` 的 auto modality、单次最多 20 条、
  resume 和 `--allow-write` 入库。
- `project: shuheng` 不在 `WB_SCHEDULE_SCOPE` 时必须 inactive；reconcile
  不得加载新 label。
- 本设计不改变其 source、限制、timeout、错误处理或 knowledge 写入契约。

### 8. 配置与 owner 边界

| 事实 | 唯一事实源 |
| --- | --- |
| 6 个任务的 ID、project、启用、schedule、action、任务级 source | `configs/schedule.yaml` |
| task ID 到 command、timeout、owner_app/skill_id、run_at_load | `apps/schedule/conf/task-bindings.json` |
| Scheduler job/schedule/action/source schema | `apps/schedule/conf/schema.json` |
| 当前机器 active project 集合 | process env / 根 `.env` 的 `WB_SCHEDULE_SCOPE` |
| 日报/摘要/周报 source、output root、missing policy、bootstrap | `configs/lark-report.yaml` |
| 日报固定文件名、source admission、摘要结构与限额 | `apps/lark/conf/` 与 `lark` 报告契约 |
| Lark 外部资源与本机目标 | `configs/lark.yaml`、`configs/local/lark.yaml` |
| 数据生命周期 domain enabled 与 cooldown | `configs/lifecycle.yaml` |
| 生命周期固定 project/source/action/archive/delete 协议 | `apps/workspace/conf/lifecycle.yaml` |
| 生命周期 workflow、人工 preview/apply/restore/status | `workbench/wb-lifecycle/` |
| Governance repo 学习源、review window、signal threshold、candidate 上限 | `configs/learning.yaml` |
| Skill structural Scope/dependencies、enabled、projects/owner 与非重复通用边界 | `configs/skills.yaml` |
| Model Stage business contract 与可选 headless execution policy | owner Source 的 `stages.yaml`；`workbench/wb-model/config/{profiles,overrides}.yaml` |
| 固定 pipeline、adapter、schema、命令和安全下限 | `apps/<owner>/conf/` |
| Secret | 根 `.env` 或外部 secret store |

Lark report 配置边界为：

- `configs/skills.yaml#skills.lark-report-flow` 只保留
  `enabled/structure/projects/owner`，以及未被报告配置重复声明的通用 process
  边界；
- `daily-report` / `weekly-report` 的 source 和 report output/options 只在
  `configs/lark-report.yaml` 登记；
- `configs/lark-report.yaml` 不反向复制 skill 加载面、project owner、
  Model Stage、schedule 或命令；
- loader 和 doctor 必须拒绝同一 report source/output 同时出现在两处。

### 9. 存储边界

| 类型 | 路径 | owner / 生命周期 |
| --- | --- | --- |
| Context 交付物 | `baigong/outputs/lark-workflow/context/` | `lark-report-flow`；日报稳定输入（历史落点零迁移） |
| 关联文档共享池 | `baigong/outputs/lark-workflow/docs/` | `lark-docs`；当前可见 Markdown 与展示资产（历史落点零迁移） |
| 文档不可变版本 | `baigong/outputs/lark-workflow/doc-state/versions/` | `lark-docs`；由 context manifest 的 hash 固定引用（历史落点零迁移） |
| 日报与摘要 | `baigong/outputs/lark-report/daily/` | `lark-report`；周报唯一上游 |
| 周报 | `baigong/outputs/lark-report/weekly/` | `lark-report`；本地 preview |
| Lark 活动事务 | `runs/baigong/lark-{workflow,report}/active/` | owner；终态清理 |
| Pinned/workweek/cursor state | `runs/baigong/lark-{workflow,report}/state/` | 本机可重建状态 |
| Lifecycle archive | `$WB_ROOT/archives/<project>/<domain>/<period>/` | `workspace`；manifest 驱动、可恢复 |
| Lifecycle quarantine | `$WB_ROOT/archives/.quarantine/<run-id>/` | `workspace`；等待精确 cleanup plan 的人工确认 |
| Lifecycle cursor/inventory | `runs/<project>/wb-lifecycle/state/`、`runs/global/wb-lifecycle/state/` | `workspace`；按 project/global domain 独立推进 |
| Governance report | `outputs/wb-governance-review/` | `wb-learning` 编排；当前交付物 |
| Learning candidate | `documents/learning/candidate.*.md` | `wb-learning`；promoted/rejected 后删除 |
| Canonical evidence | `history/tasks/` | `wb-finalize`；tracked 脱敏事实 |

任何任务不得把完成后的原始日志、Provider transcript、完整对话或 secret
复制进 outputs、candidate、memory 或 contract。

### 10. Contract 关系

- 本文件持有具体任务拓扑、跨 owner 数据流和任务产物协议。
- `scheduler.md` 持有通用 job/scope/binding/launchd 协议，只维护当前
  任务 readback 和引用，不复制六个任务的领域细节。
- `workbench-human-config-consolidation.md` 持有 Lark report 配置边界：
  `configs/lark-report.yaml` 持有 operation-specific sources/output/policy，
  `configs/skills.yaml` 不再复制这些事实。
- `learning-control-plane-data-config.md` 和
  `workbench-learning-profile-loop-design.md` 持有 `wb-governance-review`
  的“approved + auto_apply + owner gate”语义。
- `workbench-project-data-contract-design.md` 持有 repo 级 lifecycle owner、
  archive/quarantine 边界及 project registry 遍历语义。

## 验收标准

- Scheduler config、schema、binding 一一对应且只登记上述 6 个 job。
- `list --all-projects` 显示 6 个任务；默认 list 只显示全局任务和当前 scope
  命中的项目任务。
- disabled/inactive job 即使残留旧 plist 也被 runner hard gate 跳过。
- Context 在 `:00/:20/:40` 触发；置顶群正常每小时刷新，missed/stale 能补偿，
  失败保留最近成功状态。
- Context 关联文档跨日期复用共享 docs，日期 manifest 固定引用准确
  content hash 和不可变版本；新运行不再创建日期级文档副本。
- 日报在跨日后仍写入冻结的 `report_date`，同时产出有效的 `day.md`、
  `summary.md` 与 `source-manifest.json`，且没有远端写入。
- 周报 source bundle 只能出现日报和每日摘要；正确计算 cursor 区间、按
  日期/content hash 去重、刷新当前/下一周 state，失败不推进 cursor。
- Lifecycle 首次或 config fingerprint 变化时只建立 baseline；后续覆盖 repo、
  global 和所有登记项目的 runs/outputs/history/knowledge/archive/tracked facts。
  只有显式 producer adapter 可产生 archive/manifest/quarantine，scheduled run
  不发生物理删除。
- Lifecycle 报告分别给出活动目录、文件数量、当前性和磁盘指标；磁盘减少只在
  cleanup plan 获得单独确认、quarantine 与 manifest 完整一致并完成后计入。
- Governance report 展示 12 类 repo 学习源并区分 `usage_observation` 与
  `lifecycle_handoff`；只有 canonical TaskRecord anchor 可生成合法 candidate。
  未批准 candidate 不晋升，批准但 owner/validation/dirty gate 不满足时保持
  pending。
- launchd 只加载 canonical label，并严格遵守 scope/runnable gate。
- 本文件与相关领域 contract、loader、schema 和 readback 保持一致。

## 验证方式

修改本契约覆盖的配置、loader、schema、workflow、owner 或数据协议后，必须
基于精确 task-owned 文件运行 `validation_selector`，并至少执行：

```bash
.bin/agent_python config-doctor --json
.bin/agent_python -m apps.schedule.cli list --all-projects --json
.bin/agent_python -m apps.schedule.cli doctor --json
.bin/agent_python -m unittest apps.schedule.tests.test_task_integration
.bin/agent_python -m unittest apps.lark.tests.test_lark_automation
.bin/agent_python wb-learning doctor --json
.bin/agent_python -m apps.agent.skill_execution validate
.bin/agent_python -m apps.workspace.fact_owner doctor --json
.bin/agent_python wb-design doctor --json
```

定向测试必须覆盖：

- pinned refresh 的 `:00`、stale、missed、run_at_load；
- 共享文档路径、标题冲突、内容版本/hash、日期 manifest pin 和旧目录只读保留；
- 日报跨日冻结、三产物原子性、摘要固定结构、source admission/allowlist 与
  无静默整源截断；
- 周报日报-only source、cursor、首次 bootstrap、周五/周六幂等；
- lifecycle baseline/config rebaseline、完整 inventory、repo/project domain
  cursor、cooldown、consumer freshness/manifest SHA、Git tracked/protected
  descendant blocker、archive/checksum/quarantine/restore 与 no-physical-delete；
- cleanup 删除前 quarantine 全文件集/size/SHA 校验和 completed audit；
- governance repo 学习源的路径 containment/遍历预算、使用证据分级、
  TaskRecord-only candidate 门禁、approved auto_apply、owner/dirty/validation
  failure。

live reconcile 后还必须用 scheduler doctor 回读 scope、label、last status 和
warning；日报/周报只验收本地产物与 `remote_write.skipped=true`，不得通过
验证命令隐式发布飞书或物理删除 quarantine。

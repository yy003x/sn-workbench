---
design_id: workbench-human-config-consolidation
design_type: architecture
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-21
notes: 2026-08-17 lark skill 域拆分——lark-workflow 退役,拆为 lark-docs/lark-meeting/lark-im/lark-data/lark-report-flow(场景组合),lark 为 manager 域 internal 注册;正文已同步当前事实,残余 lark-workflow 字样仅为历史落点(outputs/runs 零迁移)或沿革审计引用。
---

# Workbench 人读配置按 Skill 与定时任务收敛

## 结论

人读配置按 `skill` 与定时任务两个维度组织：

- `configs/skills.yaml` 统一维护全部 Skill 的结构 Scope/dependency、启用状态、业务适用项目和可选
  数据边界；Source 与 Host Projection 从结构 Scope 唯一推导。
- 业务 Stage 由各 Skill Source 的 `stages.yaml` 持有 portable contract；`wb-subagent` 与
  `wb-model` 只消费 self-contained execution metadata，并在各自目录维护可选宿主/profile 策略。
- `configs/schedule.yaml` 统一维护全部定时任务的身份、启用、实际触发时间、动作和输入数据源。
- `configs/lark.yaml` 只维护 Lark profile 与外部资源目录；
  `configs/lark-report.yaml` 维护日报/摘要/周报专属 source、output、缺失策略和
  cursor bootstrap；其它 Lark workflow 的稳定数据根归入对应 skill item。

路由算法与任务命令绑定属于机器配置，分别位于 `apps/agent/conf/` 与
`apps/schedule/conf/`；Host Projection lifecycle 由 `wb-create-skill` 管理，不再维护第二份
Runtime projection registry。

## Skill 人读配置

`configs/skills.yaml` 以 `skills.<id>` 为 item，公共字段限定为：

| 字段 | 含义 |
| --- | --- |
| `enabled` | 当前 skill 是否进入有效加载面 |
| `load` | `global`、`develop`、`project` 或 `internal` |
| `projects` | `project` skill 的所属项目，或共享数据 skill 的适用项目 |
| `owner` | 声明 `data` 时负责该稳定数据边界的 manager |
| `data` | 可选的数据来源和输入、过程、输出根 |
| `options` | 只有明确需要人工控制时才增加的 skill 专属参数 |

所有 source skill 都必须登记。`data` 采用 opt-in：未声明时 skill 仍可启用和
加载，只是不进入集中数据目录契约。`configs/skills.yaml` 不叠加本机覆盖。

### 数据只控制两层

`data` 只允许：

```yaml
data:
  sources: []
  input: {}
  process: {}
  output: {}
```

- `sources` 描述外部或逻辑数据来源。
- `input` 是运行时真实读取的稳定根。
- `process` 是执行过程数据和活动事务根。
- `output` 是正式结果数据根。
- `active/logs/tmp/state/cache` 等内部逻辑目录由 skill 项目自行声明和派生，
  不继续展开到全局配置。

兼容模块 `apps.workspace.skill_access` 与 `apps.workspace.write_policy` 从这份
配置生成旧调用接口；它们不再持有另一份配置事实。

### 描述与执行功能

skill 的描述、触发边界、Workflow 和执行功能继续由对应 `SKILL.md` 持有，
避免在 YAML 中复制后漂移。`skills/index.json` 由 source skill 与
`configs/skills.yaml` 生成；Workbench skill readback 再聚合 source metadata
与 `enabled/structure/projects/owner/data/options`。

## Model Stage 与 sn-cli

各 Skill Source 的 `stages.yaml` 按 Stage 组织稳定业务 contract。每个登记项：

- Stage 只声明业务 description/effects/delegation/completion 与 optional execution hints；
- Stage 禁止声明 executor、transport、profile、model、provider、tool 或 reasoning effort；
- `public/wb-model/config/profiles.yaml` 维护 generic quality → profile 映射，
  `config/overrides.yaml` 只提供可删除的部署优化；
- `public/wb-subagent/config/hosts.yaml` 只维护宿主能力与 generic quality 映射；
- 删除任一 execution extension 后，业务 Skill contract 仍必须完整。

## 路由与投影

`apps/agent/conf/skill-routing.yaml` 是机器读配置：它维护完整短语、语义候选
边界和路由质量门槛，不作为人工启用清单。

`configs/skills.yaml#skills.<id>.structure` 是结构 Scope、project 与 dependency 的唯一人读事实；
`configs/skills.yaml#control_plane.projections.home_envs` 是 Public Host HOME 环境变量名的唯一数组。
创建、更新、检查、doctor、清理和 rollback 必须复用同一 resolver；没有变量就没有对应投影，也不
回退固定用户目录；数组为空时不执行任何用户级 Host 投影或清理。
`~/.agents/skills` 仅保留显式 `--surface` 能力，不由 `make skill` 默认执行。Workbench、Project
分别投影到仓根 `.agents/skills` 与 `<project>/.agents/skills`。`skills/index.json` 是生成索引，
不手工维护 projection 清单副本。

## 定时任务

`configs/schedule.yaml` 每个任务 item 维护：

- `id/project/name/description/enabled`
- 结构化 `schedule`，其中 `summary` 供人读，`type/entries/seconds` 是实际触发事实
- 稳定 `action.target/operation`
- 输入 `sources`

`apps/schedule/conf/task-bindings.json` 只维护 `owner_app/skill_id`、命令、
timeout 和 launchd 行为，不得重复 `trigger`。Scheduler loader 要求人读任务
与机器 binding 一一对应，并校验 `action.target` 与 binding owner/skill 一致。

任务调用 skill 时默认继承该 skill 的数据边界；只有任务真实存在差异时才在
task item 的 `sources` 中声明。

## Lark 领域配置

Lark 不按自动化脚本、知识库同步或远程助手分别维护人读配置。当前边界为：

| 维度 | 人读事实源 | 内容 |
| --- | --- | --- |
| 外部资源 | `configs/lark.yaml`、`configs/local/lark.yaml` | profile 别名，以及群、日历、知识库、身份、目标等外部资源；真实标识只写本机层 |
| Skill | `configs/skills.yaml#skills.lark-*` | 来源启用、来源根、输入/过程/输出根和少量人工开关 |
| 报告 operation | `configs/lark-report.yaml` | 日报、每日摘要和周报的 source、output、missing policy、publish 开关与首次 cursor |
| 定时任务 | `configs/schedule.yaml` | 启用、触发时间、动作和任务特有来源 |
| Model Stage | `skills/baigong/lark-report-flow/stages.yaml` + `public/wb-model/config/` | portable business contract；generic headless quality/profile policy 与可选 override |

固定路由、IM 同步算法、报告 Pipeline、来源 adapter、正文校验、同步并发、
日志和远程助手执行细节归各自 `apps/lark*/conf/`。项目归档、知识派生数据
整理与终态 run 清理由 repo 级 `wb-lifecycle` 统一编排：
人工策略在 `configs/lifecycle.yaml`，固定 adapter/schema 在
`apps/workspace/conf/lifecycle*.{yaml,json}`，不属于 Lark 自动化配置。

## 配置边界

- 人会调整的启用、加载、profile、任务 schedule、动作、数据来源和稳定目录写
  `configs/`。
- 固定 schema、路由机制、投影位置、fallback/progress 和命令 argv 写所属
  `apps/<owner>/conf/`。
- skill 内部细目录和精细过程参数留在 owner 实现；只有明确要求人工控制时，
  才迁入对应人读 item。
- Secret 只写 `.env` 或外部 secret store。
- `knowledge.yaml` 等其它领域配置仍按各自 owner 维护，不因本契约机械合并。

## 验证

当前实现通过：

- `config-doctor --json`
- `skill_execution validate`：22 个 Stage
- live `sn-cli profile list`：effective policy 使用的 6 个 profile 均存在
- `skill_index --check`
- `skill_doctor lint`
- Scheduler doctor：6 个任务，配置错误为 0
- Stage/dispatcher、router/projection、skill scaffold、Scheduler、Workspace
  数据边界与 skill readback 单测

投影 `--check` 只读展示实际外部 surface 漂移；修复 active 用户级或项目 surface 软链属于独立外部
写入，不由本配置迁移自动执行。

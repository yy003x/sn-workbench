---
design_id: workbench-project-data-contract-design
design_type: data-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---

# Workbench Project Data 契约

## 数据角色

| 角色 | 路径 | Owner |
|---|---|---|
| 项目知识 | `<project>/knowledge/` | knowledge manager |
| 项目规则与记忆 | `<project>/rules/`、`<project>/memory/` | 对应 rule owner / `wb-learning` 受限 memory writer |
| 项目资料 | `<project>/documents/{guides,designs,research,insights}/`（按需） | `wb-work` / `wb-design` / `wb-research` |
| 项目交付物 | `<project>/outputs/<producer>/` | producer manager |
| Repo 学习、洞察与稳定偏好 | `documents/learning/`、`documents/insights/`、`memory/preferences.md` | `wb-learning` |
| Project learning candidate | `<project>/documents/learning/` | `wb-learning` |
| Project learning 输出 | `<project>/documents/insights/`、`<project>/memory/preferences.md` | `wb-learning`，仅确认后的受限 writer |
| Repo 设计与研究 | `documents/designs/`、`documents/research/` | `wb-design` / `wb-research` |
| 活动 project run | `runs/<project>/<owner>/` | 对应 manager |
| 活动 global run | `runs/global/<owner>/` | 对应 manager |
| Skill 写入事务 | `runs/<project|global>/<skill>/active/<run-id>/` | `wb.workspace.run_journal` |
| Lifecycle cursor/inventory | `runs/<project>/wb-lifecycle/state/`、`runs/global/wb-lifecycle/state/` | workspace lifecycle owner；按 project/global domain 独立 |
| 可恢复归档 | `archives/<project>/<domain>/<period>/` | workspace lifecycle owner；manifest + checksum |
| 待清理 quarantine | `archives/.quarantine/<run-id>/` | workspace lifecycle owner；不由 scheduler 物理删除 |
| Workbench TaskRecord | `history/tasks/` | `wb-finalize` |
| Workbench TaskRecord 运行锁 | `runs/global/wb-finalize/state/` | `wb-finalize` |
| Agent Session | `~/.sn/sessions/` | `sn-cli` |
| Runtime Run/State | `~/.sn/state/runtime.db`、`~/.sn/tmp/` | `sn-cli` |

`<project>` 同时表示 project id 和仓库根下的同名目录。标准化数据 producer
的 owner、适用项目和稳定输入/过程/输出根以 `configs/skills.yaml` 为唯一事实源；
manager 固定入口与默认项目位于 `apps/workspace/conf/managers.yaml`。只有声明
`skills.<id>.data` 的 skill 受目录契约约束，未声明 `data` 的通用执行或控制
skill 不受限制。调用方使用 skill access / workspace path API，不自行拼接路径。

## 生命周期

- Workbench `runs/` 只保存 manager 与业务流程的活动状态、锁、日志和写入事务。
- Agent Session 是持久化事实源；一次性 task 可标记为 `ephemeral`，由 `sn-cli` 的保留策略清理。
- Runtime Run 的权威状态与结构化结果存于 SQLite；Session 通过 `run_id` 关联
  Run，不复制结果文件，也不维护独立 History 目录。
- Skill 写入事务调用 `finish()` 后删除 `active/<run-id>`。
- 当前工作树不保存 Agent session、provider transcript 或终态 Agent run；这些属于 `~/.sn`。`history/` 只保存独立的脱敏任务语义。
- Secret、完整 prompt、完整原始对话和 provider 凭证不得写入长期资产或运行日志；TaskRecord 仅允许保存当前任务相关用户输入并先脱敏。
- `wb-lifecycle` 是 Agent 自我清理的唯一 owner；每月扫描 repo 与 project
  registry 的全部登记项目，覆盖 runs、outputs、history、knowledge、archive、
  repo-local 可重建 cache/dependency/build 产物和 Git tracked 当前事实。首次或
  config fingerprint 变化时只建立 baseline，
  后续窗口为上一次成功 cursor 到本次冻结执行时间。
- Scheduled lifecycle 只有 `producer_outputs` 的显式完成/消费 adapter 可以
  执行可恢复归档；普通 outputs、knowledge、runs、history 和治理产物只形成
  candidate/handoff，repo/project Git tracked facts 只做 inventory。
  `.cache/knowledge` 交 knowledge owner，其它可重建 cache、`.venv`、依赖和
  build 产物交 workspace owner，均不自动删除。任何包含活动、
  state、锁、临时或 Git tracked descendant 的父分区保持 `keep`。
- Scheduled lifecycle 不物理删除 quarantine。物理清理必须针对精确 cleanup
  plan 再次获得用户确认，并在删除前校验 quarantine 与 manifest 的文件集、
  size 和 SHA；restore 必须显式 project/domain/period 且目标存在时 fail closed。

## Producer 边界

- `wb-finalize` 只持久化 Git 跟踪的脱敏 TaskRecord；待反馈集合从 TaskRecord 派生，本机只保存并发写锁。
- `wb-learning` 直接写当前 candidate/reference 和确认后的 repo/project insight、稳定偏好；路径只从 `configs/skills.yaml` 解析。
- `wb-learning` 对 TaskRecord 文件系统保持只读，只能通过 `wb-finalize link-learning|resolve-learning|list-learning-resolutions` 维护 candidate 引用与最小 fingerprint resolution。
- `wb-design` 只维护根或项目 `documents/designs/{pending,contracts}/`；跨项目写根，项目专属写项目目录。
- `wb-research` 把跨项目长期研究写根 `documents/research/`，项目专属长期研究写 `<project>/documents/research/`；两者活动事务都写 global runs。
- `sn-cli` 维护 Agent execution、Run、Session、context manifest 与 Runtime
  state；Workbench `task`、`api`、`schedule` 只维护业务控制状态和 BFF view
  model。
- 列入 `configs/skills.yaml` 的领域 producer 只写该配置声明的项目数据根。
- 数据生命周期人工 policy 只在 `configs/lifecycle.yaml` 维护
  domain enabled 与 cooldown；固定 project/source/action、adapter、exclude、
  archive/delete/schema 只在
  `apps/workspace/conf/lifecycle.yaml` 与
  `apps/workspace/conf/lifecycle.schema.json` 维护。旧项目级 archive/GC
  scheduler 不再形成第二套 owner。

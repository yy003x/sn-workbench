---
design_id: workbench-skill-role-contract
design_type: skill-role-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-21
---

# Workbench Skill 角色与协作契约

## 结论

Workbench 的主任务链收敛为：

```text
wb-chat → wb-repo → wb-design? → wb-work? → wb-repo review? → wb-design align? → wb-git? → wb-finalize
```

- `wb-chat` 只路由和轻量回答。
- `wb-repo` 只读收集仓库事实并完成理解、诊断、review 和 health。
- `wb-design` 先讨论、准备和自主补证，再做深度设计与实现交接；实现后负责核验并收敛当前契约。
- `wb-work` 完成本地实现、已定位问题修复和真实验证。
- `wb-subagent` 是可选 internal adapter：只把闭合 `SubagentRequest/v2` 解析为 Codex/Claude 原生
  fresh-subagent launch plan，不持有业务 prompt 或副作用。
- `wb-model` 是可选 generic headless extension：只消费闭合 `ModelExecutionRequest/v1`，按 quality
  与可删除的部署 override 选择 profile；不持有业务 Stage、prompt、授权或 durable Session。

Workflow 留在 skill 内，以 `resolve → prepare → produce → apply? → review → result` 表达职责；不建立 Manifest、通用 Runtime、checkpoint 或审批配置。

## 核心 Owner

| Owner | 稳定职责 | 明确不做 |
| --- | --- | --- |
| `wb-chat` | fast route 未命中时选择唯一 owner；轻量路径/状态问答 | 仓库综合、设计、实现、Git |
| `wb-repo` | context、understand、diagnose、review、health | 实现修改、真实验证、设计决策 |
| `wb-design` | discussion、decision、pending contract、handoff-plan、align/promote | 全仓扫描、根因诊断、实现 |
| `wb-work` | implement、repair、validate | 开放式诊断、长期契约、Git commit |
| `wb-git` | status/diff、scoped staging、commit plan/message、本地 commit | 实现修改、push、历史改写 |
| `wb-finalize` | 核对证据并保存脱敏 TaskRecord | 修改任务产物、复制 Provider transcript |

领域数据仍由领域 owner 管理：`wb-knowledge`、`wb-design`、Lark/stock/content 等 manager 的正式写入入口不能被 `wb-work` 绕过；规则文件的安全写入走 `wb-rules` manager（internal skill，与 `wb-model` 同构，由 `wb-work`/`wb-learning` 调用落盘，不参与业务路由）。

## 标准路径

### 仓库理解

```text
wb-chat
→ wb-repo context/understand
→ result
```

### 复杂设计与实施

```text
wb-chat
→ wb-repo context
→ wb-design clarify
→ wb-design design
→ wb-design review（最多三轮，原位改造）
→ wb-design plan
→ wb-work implement
→ wb-work validate
→ wb-repo review
→ wb-design align/promote
→ wb-git（仅用户要求）
→ wb-finalize
```

进入 `wb-design design` 前先完成：

```text
define → clarify? → ready
```

讨论与准备阶段不输出方案。默认最多向用户追问三批、每批最多三个问题；仓库事实执行一次初始取证和最多两次补证。用户说“把方案写下来”只创建 `pending` 供二次确认；明确要求实施后才生成 handoff 并交给 `wb-work`。review 结果只驱动设计质量状态，不参与实施授权。`wb-work` 完成后不能自行修改设计状态，必须把实际变更和验证证据交回 `wb-design`。

### 问题诊断与修复

```text
wb-chat
→ wb-repo diagnose
→ wb-work repair
→ wb-work validate
→ wb-repo review（按风险）
→ result
```

### 明确小改

```text
wb-chat
→ wb-work implement
→ wb-work validate
→ result
```

明确小改不强制先生成 design；根因不清或边界有分叉时才回到 `wb-repo` / `wb-design`。

## 各 Skill 的 Workflow

| Skill | 典型内部流程 |
| --- | --- |
| `wb-chat` | `resolve → produce → result` |
| `wb-repo` | `resolve → prepare → produce → review → result` |
| `wb-design` | `define → clarify? → ready → design ↔ review → confirm → plan → planned → execute → align → update → done|blocked`；design/review 最多三轮且原位更新；`contract-audit` 另按机器事实逐份审查当前契约 |
| `wb-work` | `resolve → prepare → produce → apply → review(验证与 diff；按风险交 wb-repo) → result` |
| `wb-git` | `resolve → prepare(diff) → produce(plan/message) → apply(commit) → review → result` |
| `wb-research` | `resolve → prepare(sources) → produce → review → result` |
| `wb-knowledge` | search 为只读流程；sync 在显式 write gate 后增加 `apply` |
| `wb-create-skill` | `resolve → prepare → produce → apply → review(index/lint) → result` |
| `wb-session` | `resolve → prepare(state/logs) → produce → apply?(session 操作) → review → result` |
| `wb-finalize` | `resolve → prepare(evidence) → apply(TaskRecord) → review → result` |
| `wb-learning` | `resolve → prepare(TaskRecords) → produce(candidate) → apply?(确认后晋升) → review → result` |
| `wb-model` | 内部边界：interactive host continuation 或 headless profile dispatch；不是业务 Workflow owner |
| `wb-subagent` | 内部边界：native Codex/Claude launch plan/receipt；不持有业务 Workflow 语义 |
| `wb-rules` | 内部 manager：规则文件安全 CRUD（校验/写入/删除，双门禁）；不持有规则语义、不参与业务路由，由 `wb-work`/`wb-learning` 调用落盘 |

## Model Stage

完整 ID 固定为 `<skill>.<stage_name>`，且只能有一个 `.`；`stage_name` 使用
snake_case。业务 Stage contract 由各 Skill Source 的 `stages.yaml` 持有；generic headless
quality/profile policy 与可选 deployment override 分别由
`public/wb-model/config/profiles.yaml`、`public/wb-model/config/overrides.yaml` 持有。
Stage 不再登记 executor、transport、profile、model、provider 或 reasoning effort。

需要 native subagent 的业务 Stage 由 owner 生成 provider-neutral、digest-bound、self-contained
`SubagentRequest/v2`；`public/wb-subagent/config/hosts.yaml` 只维护宿主能力与 generic quality
映射，不持有业务 Stage registry。业务 Stage 的 role/instructions/effects/completion 留在 owner Source。

`wb-chat.semantic_routing` 与 `wb-repo.inspect` 保持主线程执行，不进入 registry。旧
`wb-repo.review|diagnosis` 仅为 `wb-repo.investigate` 的 deprecated owner adapter，不能重复登记；
`feedback` 始终只是 investigate mode。

执行环境根据 portable hints 与自身能力选择主线程、`wb-subagent`、`wb-model` 或 durable
Session/Workflow。`isolation != required` 且 extension 不可用时允许主 Agent 直接执行；任何 optional
extension 都不得成为 correctness dependency。`wb-model` 的 generic profiles、fallback/progress 与
可选 Stage override 位于其自身 `config/`，不能改变业务 objective/effects/completion。确定性读取、
文件写入、Git 命令、tests、lint、build 和收尾不是 Model Stage。

## 输出纪律

- `wb-repo` 默认只给结论和关键证据；只有显式 `understand` 展开完整报告。
- `wb-design` 准备阶段只给当前共识、补到的事实和当前问题批次；`design` 回复 pending 摘要、路径及未授权实施提示；plan 只给实施交接；`align` 报告实际契约和剩余偏差。
- `wb-work` 只报告实际变更、验证结果、未运行项和风险，不复述整份 design。
- 模型 review 只读，不能替代 tests、lint、build 或真实 diff 检查。
- understand 中间 evidence 只在进程内传递；持久报告写入目标仓库内由 `wb-repo` 本地 contract 声明的路径。

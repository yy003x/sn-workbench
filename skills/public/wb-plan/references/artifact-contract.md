# Execution-ready Plan Artifact Contract

最终 artifact 是 Markdown。它既供人阅读，也提供足够稳定的 metadata 和结构供确定性 validator 做
基础检查。机器检查只证明结构闭合，不证明方案本身正确。

## Metadata

ready Plan 使用以下 frontmatter：

```yaml
---
plan_id: stable-kebab-id
plan_state: ready
complexity: light | standard | deep
review_status: pass
blocking_questions: 0
decision_complete: true
execution_ready: true
source_of_truth: true
execution_policy: continuous | checkpoint | manual
updated_at: YYYY-MM-DD
scope: project | global
project_id: <project-id | empty-for-global>
artifact_path: <repo-relative-path>
---
```

规划期间可使用 `plan_state: draft` 与 `review_status: pending|revise|blocked`，但 draft 不能交给执行者，
也不能通过默认 `plan-artifact check`。

## Storage Boundary

请求 `PLAN` 默认交付可回读文件，回复只给简短状态与路径，不粘贴完整计划。用户明确要求全文时可以
在回复展开；明确禁止落盘时不得写文件。摘要不满足 ready Plan 的完整性门禁。

保存时：

- 先用用户指定路径，其次用目标 Host/仓库声明的 planning owner 输出位置；无更具体约定时使用
  已明确 target repository 内的 `plans/<topic>.md`，不要求用户为了默认文件名再确认；
- 同一 objective 原位更新唯一 Plan，不覆盖无关已有文件；回读文件后运行 validator 和语义 Review；
- `scope: project` 必须提供稳定的 `project_id`；
- `scope: global` 不提供 project id；
- `artifact_path` 必须是 repo-relative path，并与被检查文件一致；
- symlink、`..`、绝对路径或 repository escape 均失败。

Plan 是执行前过程产物；目标 Host 可以另行规定更窄的持久化位置，但不得要求本 Skill 依赖私有
repository layout 才能正确执行。

无法确定合法位置，或禁止落盘且未要求全文时，报告准备进度和交付缺口；不得伪造路径、仅保留摘要
却宣称已交付 ready Plan。正式跨会话交接前必须确保执行者能读取完整产物，不依赖原始聊天。

## Core Sections

ready Plan 至少包含：

- `Objective`
- `Scope`，含 `In Scope` 与 `Out of Scope`
- `Proposed Design`
- `Execution Plan`
- `Dependencies`
- `Acceptance Criteria`
- `Verification Strategy`
- `Handoff`

按实际任务增加 Background、Requirements、Constraints、Current State、Research Findings、Decisions、
Risks、Assumptions、Open Questions 等。不要为了模板完整保留空章节。若保留 Open Questions，必须明确
它们不阻塞执行；frontmatter 的 `blocking_questions` 仍必须为 `0`。

## Task Contract

每个 task 标题使用 `### T<n>: <name>`，并至少写明：

```markdown
### T1: <name>

- Objective: <独立可理解的结果>
- Depends on: none | T2, T3
- Affected components: <路径、模块、接口或数据域>
- Changes: <要产生的行为/契约变化>
- Outputs: <可回读产物>
- Side effects: none | <会发生的本地或远端变更>
- Required authorization: <执行 owner 必须核对的目标、对象、数据、接收方和副作用>
- Authorization provenance: not-granted-by-plan | current-user-intent:<opaque-ref> | upstream-handoff:<authorization-ref>
- Preconditions: <apply 前必须成立的事实与机器门禁>
- Recovery/readback: <失败后如何恢复，以及如何回读真实状态>
- Completion evidence: <证明 task 完成的 receipt 或可观测结果>
- Acceptance: AC1, AC2
- Verification: V1
- Parallelizable: yes | no | after T2
```

只在有用时增加 Context、Inputs 和 Risks。`Side effects: none` 的纯读取任务仍必须说明所需授权与
provenance、
前置条件、失败恢复与完成证据，避免执行者自行猜测。`Depends on` 只能引用当前 Plan 中存在的 task
ID；依赖必须无环。执行顺序由依赖决定，不由标题序号暗示。可以用小型 ASCII DAG 补充理解，但不要
引入 Graph Framework。

`execution_policy` 的选择规则见 [execution-policy.md](execution-policy.md)。它只控制批次推进方式，
不能扩大 task 已声明的授权或副作用。Plan 只是记录 required scope；`not-granted-by-plan` 明确表示
执行 owner 必须从当前用户意图或可验证 handoff 重新取得 provenance。其它两个值必须携带宿主提供的
opaque reference，不能由规划模型自行编造。

## Acceptance 与 Verification Mapping

Acceptance 使用稳定 ID：

```markdown
- AC1: <observable outcome>
- AC2: <observable outcome>
```

Verification 必须引用它证明的 Acceptance：

```markdown
- V1 (AC1): <最强、直接、可重复的 evidence method>
- V2 (AC2): <method>
```

Acceptance 描述成功结果，不写“开发者修改某文件”。Verification 可以是 build、unit、integration、
E2E、API behavior、persisted state、static analysis、logs/metrics、compatibility check 或必要人工检查。
`wb-plan` 只定义这些方法，不执行最终验证。

## Handoff Contract

Handoff 至少写：

```markdown
- Review status: PASS
- Start with: T1
- Fixed decisions: D1, D2 | none
- Remaining assumptions: A1 | none
- Do not redesign: <执行者不得自行推翻的产品/架构决定>
- Plan correction: <发现事实冲突时停止受影响 task，带证据回到 planning 更新 Plan>
```

执行者只把本 Plan 当作需求与设计 Source of Truth；实施产生的新事实若实质改变 Plan，不得静默改造
目标，应暂停受影响步骤并回到 Planning 做 minimal invalidation。

## Deterministic Check

```bash
python3 <wb-plan-dir>/scripts/validate_plan.py check path/to/plan.md --repo <target-repo> --json
```

检查器验证：

- ready frontmatter；
- core sections 与 task fields；
- execution policy、side effects、authorization、preconditions、recovery/readback 与 completion evidence；
- task ID 唯一、dependency 存在且无环；
- Acceptance ID 被 Verification Strategy 覆盖；
- Handoff 的 review/start/fixed decisions/assumptions/no-redesign/correction 字段；
- 明显未替换的模板 placeholder。

语义 Review 仍需确认 Plan 是否 self-contained、decision-complete、execution-ready。

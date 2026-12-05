---
name: wb-plan
description: "Discuss, decide, design, plan, or prepare a non-Skill task for execution. Automatically check context sufficiency, clarify material gaps in rounds, and report concise readiness. Selects DISCUSS, DECIDE, DESIGN, or PLAN depth; not for Skill lifecycle changes, implementation, deployment, or final verification."
metadata:
  short-description: "讨论、判断、设计并规划非 Skill 任务"
  category: public
---

# wb-plan

## 概览

`wb-plan` 是非 Skill 任务“想清楚怎么做”的通用 owner。它根据用户真正需要的结果停在
`DISCUSS`、`DECIDE`、`DESIGN` 或 `PLAN`，不会把简单讨论机械扩张成 execution graph。

只有 `PLAN` depth 才必须收敛成 `self-contained`、`decision-complete`、`execution-ready` Plan，保证
后续执行者无需原始对话即可实施。所有 depth 都不实施、不部署、不执行最终验收，也不借规划之名
修改业务源码。请求 `PLAN` 包含交付计划产物，不包含业务实施；保存边界见“State 与 Artifact”。

## 触发与边界

以下请求使用本 skill：

- 用户显式调用 `$wb-plan`、`/wb-plan` 或 `skill: wb-plan`。
- 用户要求一起讨论做法、判断技术取舍、设计系统/模块/API，或形成实施前 Plan。
- 用户要求把已讨论的非 Skill 方案准备到可执行、检查上下文是否足够，但尚不要求实施。
- 输入仍模糊，需要澄清、补证、设计与决策后才能达到用户要求的输出深度。

相邻能力按最终交付物区分：

- 目标本身是外部调研、比较或 findings：交给 `wb-research`；本 skill 内的 Research 只消除会改变 Plan 的不确定性。
- 只读解释、定位或理解 repository：交给 `wb-repo`；本 skill 可以消费其 evidence。
- 只要业务对象本身是 Skill（包括职责、Stage、schema、prompt、routing metadata、subagent policy、
  create/modify/review/rename/deprecate/evolve/validate），立即 handoff 给当前 Host 的 Skill lifecycle
  owner；本 skill 不再生成竞争 Design 或 Plan。
- 工程系统、AI 平台、研发工具或项目的命名需求由本 skill 保持用户侧设计入口；定位和约束闭合后可
  使用当前 Host 提供的命名能力生成、过滤并评审候选，本 skill 负责把结果交付给用户。
- 实现、修复或执行真实验证：交给 `wb-work`。
- 历史设计 artifact 可由 `wb-repo` 只读检查；本 skill 不承接任何 Host 私有 lifecycle。
- 用户改变需求后，先更新当前 planning artifact，再把新的 ready Plan 交给执行 owner。

## 核心不变量

- `plan != execute`，`plan != verify`。
- Workflow 描述应该发生什么；当前 Agent Harness 自行选择 inspect、search、research、ask、delegate、write 等具体能力。
- 不硬编码 Codex、Claude Code 或其它 Harness 的工具名、模型名和调用参数。
- `DISCOVER / DEFINE / RESEARCH / DESIGN / PLAN / REVIEW` 是自适应逻辑阶段；没有独立 I/O/Validation/Retry boundary 时不要写入 owner-local `stages.yaml`。
- 不因为 prompt、模型、reasoning、fresh context 或 subagent 不同而增加 Stage。
- 不静默发明产品需求。为了继续而采用的合理假设必须显式记录。
- `ONE OBJECTIVE = ONE PRIMARY PLANNING OWNER = ONE EXECUTION SOURCE OF TRUTH`；handoff 后原 owner
  停止，不并行生成第二份 Plan 或 implementation handoff。

## Output Depth

先判断用户当前想得到什么，不要求用户手工选择 mode：

| Depth | 典型意图 | 核心产出 | 当前完成门禁 |
|---|---|---|---|
| `DISCUSS` | 一起聊、帮我想想、先别形成计划 | Working understanding、建议、解释、下一步问题 | 当前讨论已被充分回答；不要求 Plan |
| `DECIDE` | A/B 取舍、技术判断、合理性评估 | Decision、rationale、evidence、alternatives、trade-offs、risks | 决策及其边界清楚 |
| `DESIGN` | 架构、API、数据库、模块或技术方案 | self-contained target design 与 material decisions | 设计可独立理解且重大决定已解决 |
| `PLAN` | 先规划、执行计划、任务拆解、完整落地计划 | execution graph、acceptance、verification、handoff | self-contained、decision-complete、execution-ready |

用户说“先讨论、不形成计划”时不得生成 Execution Graph；只要求 Design 时不机械拆任务。用户后续
要求加深时复用同一 objective 的 facts/decisions，继续到下一个 depth，不重做无关内容。

## 可见交互与准备状态

触发后先用 1–2 句提示正在使用 `wb-plan`、当前目标、准备核对什么以及是否仅做准备。
自动检查当前目标的信息充分性，不等待用户手动要求追问。只针对当前 depth，不把普通讨论强制
扩展成正式 Plan；“准备到可执行”但任务简单时可闭合目标、证据、范围、禁止项和验收，交给执行
owner 使用任务说明；重大设计或依赖未定时才加深规划。

需要用户补充时，每轮提 3 个问题；只剩 1–2 个真实缺口时只问剩余项，不凑数。先自行取证，
每题说明会改变什么并给推荐，问题编号且彼此独立。回答后保留已确认内容、更新剩余缺口并重新检查；
只回答部分问题不算全部闭合。一直追问到当前目标信息足够，不重复已回答的问题，也不增加无关必问项。

阶段变化和准备完成时只给简短状态：已做哪些检查、信息是否足够、还缺什么、产物路径和下一步。
信息就绪、实施授权、环境可用性分别判断，不以“准备好了”代替证据或最终验收；有环境盲区时具体说明。
未通过 Review 不声称 ready。默认不在回复粘贴完整 Plan 或 task graph，全文交付规则见下节产物边界。
用户仅要求准备时到此停止；原请求已明确“规划后实施”时，Host 保留原授权并连续交给执行 owner，
不要求用户再生成指令或再次确认。同一 Agent 可以切换 owner，不要求另开 Agent；无 handoff 能力时
明确报告限制，不伪称已启动执行。只读“继续”和普通补充回答不能授权新的写入或扩大范围。

## Workflow

对齐仓库公共流程：

```text
resolve → prepare → produce → apply(plan artifact only)? → review → result
```

其中 `produce` 内按目标 depth 和复杂度自适应使用：

```text
DISCOVER? → DEFINE? → RESEARCH? → DESIGN? → PLAN? → REVIEW
```

- `DISCUSS`：`DISCOVER ↔ DEFINE`，必要时补最小 Research，然后回答当前问题。
- `DECIDE`：`DEFINE → RESEARCH? → DECIDE → REVIEW`。
- `DESIGN`：`DEFINE → RESEARCH? → DESIGN → REVIEW`。
- `PLAN`：按复杂度选择 `DEFINE → PLAN → REVIEW` 到完整
  `DISCOVER ↔ DEFINE → RESEARCH ↔ DESIGN → PLAN → REVIEW`。

复杂度由当前不确定性、影响面、决策成本和可逆性自动判断，不要求用户选择。输入已经回答的问题
不得重复询问；某个逻辑阶段没有实质工作时直接跳过。详细流转、问题门禁和 change handling 见
[references/workflow.md](references/workflow.md)。

## DISCOVER 与 DEFINE

维护持续更新的 Working Understanding，至少关注 outcome、background、motivation、users、scope、
constraints、preferences、non-goals 和 success conditions。

先判断当前上下文与需求功能，再做聚焦的仓库现状取证（只读，只取会改变规划的文件、约定与现状），
然后判断信息是否充分，并列出 Material Unknowns——包括修改边界不明确：影响面、触碰的模块与文件、
与现有功能或约定的分界。只有未知项会实质改变 goal、scope、architecture、strategy、compatibility、
migration、security、cost、major UX、risk 或 acceptance 时才问。
采用：解释缺口 → 给出推荐 → 每轮提 3 个问题 → 回答后重检；不足 3 个不凑数。不要发送长调查表。

把理解收敛为 Canonical Requirement，并明确区分：

- `FACT`：用户或可信 source 已明确提供。
- `DECISION`：已明确做出的产品或技术选择。
- `ASSUMPTION`：为继续规划暂时采用的假设。
- `OPEN QUESTION`：仍可能实质改变 Plan 的未知项。

进入后续阶段前，goal、core scope、major constraints 和 acceptance direction 必须 ready，blocking
questions 必须为零；未获用户回答的开放问题不得静默降级为 Assumption，确认闭环完成前不生成 `PLAN`
产物。用户明确允许自主决策时可以记录 Assumption 后继续，不能把假设伪装成 Fact。

## RESEARCH 与 DESIGN

Research 只回答“知道这个会不会改变设计或执行计划”。优先顺序是用户事实 → repository → 项目文档
→ config/schema/interface/test → existing convention → 官方外部来源 → 其它证据。仓库取证使用
`wb-repo`，外部当前事实使用 `wb-research`。Observed fact、inference、assumption 和 recommendation
必须分开；剩余未知不再可能实质改变 Plan 时停止。

达到 `DESIGN` 或 `PLAN` depth 前先完成必要 Design，只覆盖当前任务实际需要的 architecture、boundaries、interfaces、data/state
flow、dependencies、compatibility、migration、concurrency、failure/retry、security、observability、rollout
或 rollback。重要 Decision 记录 decision、rationale、alternatives、consequences 和 source；产品意图、
高影响或难逆决策在必要时问用户，本地实现细节由 planner 合理决定。

## PLAN depth

输出 Execution Graph，不输出普通 TODO list。每个 task 在适用时包含：

- `id`、`name`、`objective`、`depends_on`；
- `context`、`affected_components`、`changes`、`inputs`、`outputs`；
- `acceptance`、`verification`、`risks`、`parallelizable`。

任务必须可独立理解、依赖明确、结果导向并可验证；粒度以一个 capable execute agent 能直接开始并
判断完成为准。每个重要 Requirement 映射到 observable Acceptance Criterion，每个重要 Acceptance
Criterion 再映射到可重复的 Verification Method。规划只定义验证策略，不执行最终 Verify。

最终结构、任务 contract、依赖表达和 handoff 字段见
[references/artifact-contract.md](references/artifact-contract.md)。生成文件时以
[assets/plan-template.md](assets/plan-template.md) 为起点，删除不适用章节，不保留空模板。

## Change Handling

收到 Material Change 后：更新 Canonical Requirement → 标记受影响 assumptions/decisions dirty →
失效受影响的 downstream artifacts → 回到最早必要阶段 → 只重建受影响内容。例如由单机改为多实例，
通常保留无关用户需求与事实，只重新检查相关 Research、Design、Tasks、Acceptance 和 Verification。

## REVIEW

完成前按当前 depth 检查目标、scope/non-goals、constraints、current state、evidence、decisions、design、
tasks、dependencies、acceptance、verification、risks、assumptions 和 blocking questions；不存在的
下游产物不作为较浅 depth 的门禁。复杂 Design/Plan 在 Harness 支持时可用 fresh read-only reviewer；
执行位置只是 review policy，不改变业务阶段，也不建立正式 Model Stage。

Final Gate：

> 另一个 capable execution agent 不读取原始对话，只读取最终 Plan，能否直接实施并判断完成？

此 Final Gate 只适用于 `PLAN` depth。`DISCUSS`、`DECIDE`、`DESIGN` 分别使用 Output Depth 表中的完成
门禁；它们不因缺少 Execution Graph 而失败。review 不执行业务 acceptance test，也不验证尚未实现的功能。

## State 与 Artifact

Planning State 默认由当前会话维护，不创建通用状态机、Workflow Manifest 或平行 Runtime。逻辑状态
包括 current stage、readiness、artifact refs、facts、decisions、assumptions、blocking questions 和
dirty dependencies。需要跨轮持久化时，原位更新同一 objective 的 artifact；最终 ready Plan 是执行
阶段的唯一 Source of Truth，不与任何第二份 implementation handoff 并存。

默认只在回复交付结论和简短状态，不粘贴完整 Plan。请求 `PLAN` 时，完整 Plan 默认作为产物保存，
优先使用用户路径，其次使用目标 Host/仓库声明的 planning owner 输出位置；无更具体约定时使用
已明确 target repository 内的 `plans/<topic>.md`。同一 objective 原位更新唯一产物，保护无关已有文件。
保存后回读并执行 artifact 校验和语义 Review，再给路径、准备状态、剩余风险和执行起点。

用户明确要求全文时可在回复展开；明确禁止落盘时不得写文件。禁止落盘且未要求全文，或 target
repository/合法输出位置无法确定时，只报告已完成的准备与缺口，不把摘要伪装成可跨会话执行的
ready Plan；需要正式交接时先闭合交付位置/方式。`DISCUSS`/`DECIDE` 和仅准备简单任务不强制写文件；
`DESIGN` 默认给结论摘要，只有请求设计产物或保存时才写相应文件。
artifact 不得逃逸目标 repository，也不得经由 symlink 指向外部。写文件只允许写当前 planning/design
artifact，不得顺带修改业务源码、配置、部署或测试资产，也不得创建新的 pending design lifecycle。

Host、Tool/Skill 和复用边界见
[references/integration.md](references/integration.md)。

## 引用路由

- 阶段流转、问题门禁、复杂度和 minimal invalidation：
  [references/workflow.md](references/workflow.md)。
- 最终 Plan metadata、task graph、acceptance/verification 和 handoff：
  [references/artifact-contract.md](references/artifact-contract.md)。
- 选择连续执行、机器 checkpoint 或显式 manual pause：
  [references/execution-policy.md](references/execution-policy.md)。
- Host、owner 与 Tool/Skill 边界：
  [references/integration.md](references/integration.md)。
- forward-test 场景：
  [references/evaluation-cases.json](references/evaluation-cases.json)。
- 输出起点：[assets/plan-template.md](assets/plan-template.md)。

## Artifact 校验

Skill 自带确定性只读校验器：

```bash
python3 <wb-plan-dir>/scripts/validate_plan.py check <plan.md> --repo <target-repo> --json
```

它只校验 `PLAN` depth 的 ready metadata、核心章节、task dependency、acceptance-to-verification 映射
和 handoff 结构，不适用于 `DISCUSS`、`DECIDE` 或仅 `DESIGN` 的结果，也不替代语义 Review。

## 脚本依赖

- Skill-local：`scripts/validate_plan.py`，只读校验 Markdown Plan，不写运行产物。
- Root shared：无。
- External/env：无固定依赖；具体 inspect、research、ask 或 delegate 能力由当前 Agent Harness 提供。

## 安全边界

- 规划授权只覆盖读取必要事实、回答规划问题和写 Plan artifact；不产生 implementation、deploy、Git、
  remote write 或 final verification 授权。
- 不在 Plan 中复制 secret、token、cookie、private key、完整 JWT、账号密码或不必要个人信息。
- 需要登录、付费、远端写入或其它新副作用的 Research 必须遵循对应 owner 和授权边界。

## 验证

修改本 skill 后运行：

```bash
python3 <wb-plan-dir>/scripts/validate_plan.py check <ready-plan.md> --repo <target-repo> --json
python3 -m unittest discover -s <wb-plan-dir>/tests -p 'test_*.py'
```

Host 可以另外运行自己的 routing、registry 或 integration validation；这些验证不构成本 Skill 正确执行
的依赖。

## 完成标准

- 没有 blocking open question；Material Decision 已解决或以不阻塞的 Assumption 明示。
- 当前输出达到所选 depth 的完成门禁且 review pass。
- `PLAN` depth 额外满足 self-contained、decision-complete、execution-ready，task dependencies、
  observable acceptance 和 verification mapping 均清楚。
- 实际未修改业务实现、未部署、未执行最终验收。
- 最终回复简短说明已完成的检查、当前 depth 的产物或路径、信息充分性、review 状态和剩余风险；
  不默认输出完整计划。只有 `PLAN` depth 才要求执行 owner 的起点；原请求含实施时继续原授权内 handoff。

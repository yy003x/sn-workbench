---
design_id: workbench-workflow-contract
design_type: workflow-contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-20
---

# Workbench Workflow 契约

## 结论

Workflow 是 owner skill 完成一类任务时遵守的协作约定，不是独立 skill、可执行 Runtime、Manifest 或平台状态机。

Workbench 统一采用以下最小流程：

```text
resolve → prepare → produce → apply? → review → result
                         ↑          │
                         └─ revise ─┘
```

- owner skill 按任务需要选择步骤，不要求每次完整执行。
- `apply` 仅在任务确有副作用时出现。
- owner 管理的 pending/draft 写入可以发生在 `proposal-only`，但它不是实现授权，也不能产生当前 contract。
- 重要任务默认增加独立只读 `review`；是否修订、再次复核或停止由业务 owner 的明确契约决定，不能把 reviewer 结论变成实现权限。确定性验证和 diff 是 review 证据，不是 Model Stage。
- Workflow 不新增配置文件、Schema、Profile、阶段枚举、Registry、Gate、Checkpoint 或权限声明。
- 写入范围与授权继续由全局规则、项目规则和既有 write policy 负责，不在 Workflow 中重复表达。
- 只有需要独立选择模型的语义任务才登记 Model Stage；其执行配置遵守 [Workbench Model Stage 契约](workbench-model-stage-contract.md)。

## 目标

本契约只解决三个问题：

1. owner skill 完成任务时，过程应该覆盖哪些基本职责；
2. 哪些模型任务值得拥有稳定 Stage ID，以及应由当前 host agent 执行还是委托独立 profile；
3. 如何用独立只读 review 提升结果质量，而不引入一套编排平台。

本契约不解决：

- 用机器 Manifest 描述所有步骤；
- 用统一 Runtime 接管 skill 的领域流程；
- 为每次执行保存 Workflow 状态；
- 重复定义路径权限、审批、重试、超时或副作用白名单；
- 把 tests、lint、Git 命令或文件写入包装成通用 Stage。

## 适用范围

本契约约束 `wb-*` skill 如何描述和协作完成任务，以及这些 skill 中的 Model Stage 如何分层。业务领域需要可恢复状态、人工等待或 UI 查询时，由对应 app/task owner 维护领域状态机；该状态机只服务自身产品能力，不成为 `wb-*` skill 的通用编排层，也不进入本契约的 Model Stage 配置。

## 六个标准步骤

| 步骤 | 职责 | 常见执行者 | 是否可省略 |
| --- | --- | --- | --- |
| `resolve` | 明确目标、owner、project、输入、边界和期望结果 | router / owner | 否；轻量问答可隐式完成 |
| `prepare` | 回读真实文件、文档、diff、日志和必要上下文 | owner / 确定性程序 | 否；输入已闭合时可极简 |
| `produce` | 分析、设计、计划、生成、综合或形成修改方案 | owner / 模型 | 否 |
| `apply` | 执行文件、Git、命令或 API 等真实副作用 | owner / helper | 是；只读任务必须省略 |
| `review` | 检查目标覆盖、事实依据、产物、diff、测试证据和遗漏 | owner 的确定性回读；重要任务增加独立只读 reviewer | 简单任务可省略 |
| `result` | 返回结果、变更、验证证据、剩余问题，并按既有规则交给 `wb-finalize` | owner | 否 |

这些名称是共同语言，不是必须写入配置的 Phase ID，也不限制 owner 在一个步骤内使用多个工具或多次模型调用。

## 组合规则

### 只读任务

```text
resolve → prepare → produce → review? → result
```

适用于仓库理解、诊断、设计、调研综合和内容生成。输入简单、结论可直接核对时，可以省略 `review`。

### 有副作用任务

```text
resolve → prepare → produce → apply → review → result
```

- `produce` 给出要做什么，不能被解释为额外授权。
- `apply` 只执行用户已授权且全局规则允许的操作。
- `review` 读取实际产物、diff、命令输出或测试结果，不直接修改目标。
- `review` 判定为 `revise` 时，owner 按自身契约决定是否回到 `produce` 或 `apply`；不自动建立回环，也不需要通用状态机记录回边。

### 渐进设计任务

```text
resolve
→ prepare(define / clarify / ready)
→ produce
→ apply(pending)
→ review
→ handoff(wb-work)?
→ align(contract)?
→ result
```

- `define / clarify / ready` 是 `wb-design` 的专用 workflow 状态，不新增全局 Phase ID。
- `prepare` 应先通过事实 owner 自主补证；只有用户必须决定的阻塞项才追问。默认最多三批、每批最多三个问题，用户插入的新问题不消耗批次或替换当前问题；仓库证据为一次初始取证和最多两次补证。
- `apply(pending)` 只在用户明确要求写方案时发生，仍不等于实现授权。
- `wb-design.review` 最多三轮；`revise` 只触发同一 pending 的原位 design 回环，不参与用户确认和实施授权。
- 用户二次确认并明确要求落地后，`wb-design` 才生成 handoff；`wb-work` 完成实现和验证后将证据交回。
- `align` 由 `wb-design` 对齐实际实现并晋升当前 contract，不由 `wb-work` 代写事实 owner 资产。

### 确定性小任务

路径查询、格式转换、单个明确命令等任务，可以把 `resolve`、`prepare` 和 `produce` 合并在 owner 的一次处理里。Workflow 的价值是避免漏掉职责，不是强迫制造步骤。

## Review 契约

`review` 是质量复核，不是另一套权限或 Schema Gate。owner 先回读实际产物和确定性证据；重要设计、多文件修改、复杂分析和 Git 交付再增加独立只读 reviewer。

### 输入

根据任务提供最小必要内容：

- 用户目标与边界；
- `produce` 的结果；
- 有副作用任务的实际 artifact、diff、状态或测试输出；
- 支撑结论的文件、日志或引用。

### 输出

```yaml
status: pass | revise | blocked
summary: <一句话结论>
findings:
  - <需要修正、补证或说明的问题>
```

### 约束

- 独立 reviewer 只读，不直接修改被审查对象。
- review 优先检查目标是否完成、事实是否有依据、关键遗漏和明显回归，不重复整套生产过程。
- `blocked` 只表示证据不足或外部条件缺失；owner 决定如何向用户说明。
- 重要设计、多文件修改、复杂分析和 Git 交付默认增加独立 review；简单问答、纯确定性查询和低风险小改可由 owner 判断省略。
- tests、lint、build、diff check 等确定性结果可以作为 review 证据，但不升级为平台级 `Verify` 配置。

## 当前 Contract 质量门禁

`documents/designs/contracts/` 与项目
`<project>/documents/designs/contracts/` 只保存已经实现并仍然有效的约束。
`wb-design contract-audit` 按以下顺序审查：

1. **功能一致**：把每个行为、owner、路径、状态和接口映射到当前 source、
   loader、schema、配置、公开入口或测试；不能只用其它说明文档互相证明。
2. **机制合理**：检查单一 owner、单一事实源、真实消费者、失败方式和最小
   验证，删除没有消费者的平行配置、schema、registry、cache、alias 或状态机。
3. **只写当前**：正文不保存实现演进过程、曾用名称、被替代 owner、完成记录、
   变更日志、未注册 profile、待实现能力、TODO、未决问题或待选方案。变更轨迹
   由 Git 提供，任务结果由 TaskRecord 提供。
4. **无偏离叙事**：只服务单个客户端、个人、设备、过去版本、临时入口、
   本机 profile 或单次事件的规则，不写入 contract。审查结果必须逐项列出，
   并选择删除、归一为通用规则、下沉领域 owner 协议或等待用户决策。

稳定的协议版本、安全边界、显式授权门禁和真实多消费者差异，只要以统一规则
表达，就属于通用 contract，不视为偏离项。

`design_state=done` 的 contract 必须同时通过语义审查和
`wb-design doctor`。`doctor` 负责可机械判断的 frontmatter、状态、phase 和
current-only 内容门禁；语义一致性由 `contract-audit` 对照机器事实完成。

## Owner 与底座边界

| Owner | Workflow 中的职责 |
| --- | --- |
| 业务 owner skill | 选择实际步骤、组织领域上下文、拥有 prompt、执行与最终结果 |
| `wb-model` | 只为已登记 `transport=profile` 的 Model Stage 解析 profile/effort 并调用 sn-cli；session transport 由业务 owner 管理，未登记 Stage 一律由 host_agent 执行；不拥有业务流程 |
| `wb-repo` | 提供仓库证据、理解、诊断和独立只读 review；不修改实现 |
| `wb-design` | 讨论与准备、深度设计、pending 契约、实现交接，以及实现后的 align/promote |
| `wb-work` | 完成本地实现、已定位问题修复和真实验证 |
| `wb-finalize` | 按既有规则保存实质任务的脱敏 TaskRecord；不是 Workflow Runtime |
| `wb-create-skill` | 创建或重构 skill 时参考本契约，避免生成不必要的编排资产 |
| `wb-rules` | 为规则文件提供安全 CRUD（校验/写入/删除，双门禁）；不持有规则语义、不参与业务路由，由 `wb-work`/`wb-learning` 调用落盘 |

一个 workflow 只能有一个业务 owner。helper 可以执行局部能力，但不得借此改变事实 owner。

## Skill 如何表达 Workflow

Workflow 直接写在 owner 的 `SKILL.md` 或必要的 `references/` 中，使用人可读步骤和真实命令，不创建并行 Manifest。

建议只写：

```markdown
## Workflow

1. resolve：确认……
2. prepare：读取……
3. produce：生成……
4. apply：仅在……时执行……
5. review：由只读模型检查……
6. result：返回……并按需交给 wb-finalize。
```

可以省略不适用的编号，但需要让读者看出：

- 输入从哪里来；
- 核心产出是什么；
- 是否会产生副作用；
- 如何复核；
- 最终由谁收口。

## 最小不变量

1. 每条流程只有一个业务 owner。
2. 模型产出的计划或建议不能隐式执行副作用。
3. `apply` 发生的真实操作必须在最终结果中可见。
4. review 模型保持只读，不能一边审查一边修改被审查对象。
5. 事实、diff、测试输出和引用优先于模型自述。
6. Workflow 不重复全局授权、write policy、secret 和 project scope 配置。
7. 实质任务仍按现有 `wb-finalize` 契约收尾；Workflow 不另建运行历史。
8. owner 管理的 pending/draft 写入与实现授权必须分离；只有实现核验通过的设计才能成为当前 contract。
9. 当前 contract 必须与机器事实一致，只描述当前通用约束，不保存历史、未决计划或偏离叙事。
10. reviewer 建议不改变用户授权；任何自动回环必须由具体 owner 显式定义并设置确定上限。

## 扩展原则

遇到现有六步无法表达的新场景时，先判断它是否只是：

1. 某个 owner 的领域动作；
2. `produce` 或 `review` 中的一次独立模型调用；
3. `apply` 中的确定性 helper；
4. `result` 后已有事实 owner 的交接。

只有出现跨多个 owner、反复发生且无法落入上述职责的新语义时，才修改本契约。扩展优先补充文字定义，不先增加配置、Schema 或 Runtime。

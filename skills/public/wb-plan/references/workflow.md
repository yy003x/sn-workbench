# Adaptive Planning Workflow

本文件定义 `wb-plan` 的逻辑状态、readiness、问题门禁、复杂度和最小失效规则。它是 Agent 行为契约，
不是 machine Stage registry 或通用 Runtime。

## Working Understanding

持续维护以下语义；信息简单时可以只存在当前上下文，不强制落盘：

```yaml
stage: discover | define | research | design | plan | review
output_depth: discuss | decide | design | plan
complexity: light | standard | deep
desired_outcome:
background:
motivation:
users:
scope:
constraints:
preferences:
non_goals:
success_conditions:
facts: []
decisions: []
assumptions: []
open_questions: []
dirty: []
```

任何字段都必须能追溯到用户、source 或明确的 planner inference。不要把模型猜测升级为 Fact。

## Output Depth 选择

Output Depth 表达本轮最终要回答到哪里，不是 Model Stage、执行位置或持久状态：

| 用户当前目标 | Depth | 可跳过的下游工作 |
|---|---|---|
| 探索想法、共同澄清、当前不要求定案 | `discuss` | formal decision、target design、execution graph |
| 形成技术判断或 A/B 结论 | `decide` | target design 与 execution graph，除非判断本身需要局部设计 |
| 形成可独立理解的目标架构/方案 | `design` | execution graph |
| 给后续执行者一份完整落地 source of truth | `plan` | 无；必须完成必要 design、task graph、acceptance 与 verification |

选择依据是 requested outcome，不是输入中是否出现“设计”或“plan”字样。用户可以在同一 objective 上
逐步加深；进入更深 depth 时复用已经有效的 Working Understanding、evidence 和 decisions。

如果业务对象是 Skill，本 workflow 立即 invalid，handoff 给当前 Host 的 Skill lifecycle owner，并
停止生成本 skill 的 artifact。反向收到非 Skill 的普通系统设计时，Host lifecycle owner 同样只
handoff 一次。

## 复杂度选择

| 条件 | Complexity | 最小路径 |
|---|---|---|
| 边界明确、局部、低风险、无重大选型 | Light | 执行当前 depth 的最短路径 |
| 需要读取现有实现或完成有限技术设计 | Standard | `DEFINE → RESEARCH? → <depth> → REVIEW` |
| 模糊、大型、多模块、高成本、高风险或难逆 | Deep | `DISCOVER ↔ DEFINE → RESEARCH ↔ DESIGN → <depth> → REVIEW` |

复杂度可以随新信息升降。降级只省略没有实质工作的阶段，不能跳过最终 Review。

## DISCOVER

按以下循环工作：

```text
理解目标与当前上下文
→ 相关仓库现状取证（只读，聚焦会改变规划的文件、约定与现状）
→ 充分性判断：现有信息是否足以规划
→ 找出 Material Unknowns，含修改边界不明确（影响面、触碰的模块/文件、与现有功能或约定的分界）
→ 解释影响并给推荐
→ 每轮提 3 个问题，不足 3 个真实缺口时只问剩余项
→ 用户回答后更新 Working Understanding
→ 重新检查 readiness；仍有 Material Unknowns 时进入下一轮
→ 确认闭环完成后才进入后续阶段
```

一个问题只有在不同答案会改变以下至少一项时才阻塞：目标、核心范围、架构、实现策略、兼容或迁移、
安全、成本、重大 UX、风险、验收。其它未知项记录为 non-blocking assumption 或执行期细节。
修改边界不明确（影响面、触碰范围、与现有功能或约定的分界）属于核心范围类 Material Unknown。

进入 `PLAN` 产出前按上述循环收敛：开放问题逐个获得用户回答，或由用户明确允许后显式降级为
non-blocking assumption；未回答的 blocking question 不得静默带入 Plan。

用户给出模糊想法时，先用已知场景给出一个合理默认与关键 trade-off，再按每轮 3 个问题推进；
不足 3 个不凑数，信息足够则不再提问。每题独立编号、说明影响和推荐，先排除可从仓库取得的事实。
部分回答只关闭对应问题，已确认内容跨轮保留；重新检查后再问下一批，直到当前目标信息足够。
不要连续发送长问卷。用户已给完整 spec 时，只检查缺口，不重新做 Discovery 仪式。

外层会话在触发时给短提示，在阶段变化和准备完成时说明做过的检查、充分性、产物路径、限制和下一步；
默认不粘贴完整 Plan。信息、授权、环境分别检查，遵守 `SKILL.md#State 与 Artifact` 的完整产物边界。
只要求准备时保持非变更；已授权“规划后实施”时，完成 Review 后保留原授权 handoff，不再等执行口令。

## DEFINE

Canonical Requirement 至少覆盖：

```yaml
goal:
background:
requirements:
scope:
constraints:
preferences:
non_goals:
acceptance_direction:
facts:
decisions:
assumptions:
open_questions:
```

Define Gate：

| Gate | Ready condition |
|---|---|
| Goal | desired outcome 唯一、可陈述 |
| Core Scope | in/out scope 足以阻止主要范围漂移 |
| Major Constraints | 会改变方案的限制已知 |
| Acceptance | 可以定义 observable success |
| Blocking Questions | `0` |

未通过时回到 DISCOVER。用户明确允许 planner 自主决定时，选择风险最低、最符合当前证据的推荐项并
记录 Decision 或 Assumption；高影响、难逆、产品意图或显著成本决策仍需用户决定。

## RESEARCH

对每个 Unknown 执行：

```text
知道答案会实质改变 Design 或 Plan 吗？
├─ Yes → 调查最小充分证据
└─ No  → 记录边界并继续
```

优先从 repository、项目文档、config、schema、interface 和 tests 取得当前事实；需要外部当前事实时，
使用 `wb-research` 的 source plan / evidence contract。每条材料标注 `observed | inferred | assumed |
recommended`。Research Stop Condition 是继续调查已不太可能改变设计或任务图，不是“资料全部读完”。

## DESIGN 与 Decisions

只设计当前任务真正需要的维度。先说明 target state 与 boundaries，再拆任务。Decision 分三类：

- Product Decision：影响行为、范围或 UX，通常由用户决定。
- High-impact Technical Decision：breaking API、数据迁移、安全模型、分布式基础设施、高成本依赖等；
  planner 给 recommendation 与 trade-off，必要时询问用户。
- Local Implementation Decision：内部命名、普通组织方式等，由 planner 自主决定。

Material Decision 使用：

```yaml
id: D1
topic:
decision:
rationale:
alternatives:
consequences:
source:
```

## DECIDE、DESIGN、PLAN 与 REVIEW

DECIDE 输出明确选择、理由、证据、alternatives、trade-offs、risks 和 remaining material uncertainty。
能自主判断的普通技术问题由 planner 判断；产品意图、高成本、难逆或重大架构承诺采用推荐后询问。

DESIGN 输出 self-contained target state、相关 boundaries/contracts/flows、material decisions、兼容/迁移、
failure handling 与 risks。只设计任务真正需要的维度，不因没有 task graph 而降级成不完整产物。

PLAN 把已选 Design 转换成 execution graph；不再留下需要执行者重新做的重大设计分叉。REVIEW 检查：

- requirement → acceptance → verification 是否可追踪；
- task 的 context、affected components、outputs 和 dependencies 是否足以独立执行；
- 是否有互相矛盾的 Decision、Assumption 或 scope；
- 是否遗漏 migration、compatibility、failure、security 或 rollback 等当前真正相关的维度；
- 是否存在 blocking question 或要求执行者重新读取原始会话的指代。

Review 输出 `pass | revise | blocked`。`revise` 回到最早的受影响阶段，`blocked` 只用于缺少无法自主
取得的事实或用户决策。各 depth 完成门禁：

- `discuss`：当前问题被充分回答，且没有把用户未要求的结论伪装为决定；
- `decide`：Decision、rationale、trade-offs 与适用边界清楚；
- `design`：Target Design self-contained，material decisions 已解决或明确阻断；
- `plan`：artifact self-contained、decision-complete、execution-ready，且 validator pass。

Review pass 不产生实施授权。

## Material Change 与最小失效

收到新需求时：

1. 更新 Canonical Requirement，并记录变化来源。
2. 标出直接受影响的 Fact、Assumption、Decision。
3. 沿依赖只标记 downstream artifact 为 dirty。
4. 回到最早需要重做的逻辑阶段。
5. 重建 dirty 内容并重新 REVIEW；不重做无关 Research。

典型影响：

| Change | Earliest return | 通常失效 |
|---|---|---|
| 目标或用户群变化 | DISCOVER/DEFINE | scope、design、全部相关 tasks/acceptance |
| 单机改多实例 | RESEARCH/DESIGN | concurrency、storage、deployment、相关 tasks/verification |
| 只改变文案或低风险内部命名 | PLAN | 受影响 task，不重做架构 Research |
| 新增安全/兼容强约束 | DEFINE/RESEARCH | 相关 decisions、design、tasks、acceptance |
| 仅补充不改变结论的 evidence | RESEARCH | evidence refs；downstream 可保持 clean |

最终 Plan 每次更新后都重新运行 artifact validator 和语义 Review。

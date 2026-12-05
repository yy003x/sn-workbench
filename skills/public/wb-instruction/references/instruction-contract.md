# Task Instruction Contract

本文件定义 `wb-instruction` 的语义抽取、信息补全、冲突处理、输出省略和 Review Gate。它不定义
解决方案、实施计划或执行 Runtime。

## 1. 语义模型

处理输入时区分：

- `Explicit Fact`：用户或当前可信上下文明确提供的事实。
- `Requested Action`：用户真正要求后续 Agent 完成的动作。
- `Deliverable`：后续 Agent 最终必须实际交付的结果；只读任务可以是 findings，不强制代码修改。
- `Inferred Boundary`：能够从用户意图可靠推出、且只用于防止跑偏的边界。
- `Unknown Fact`：执行阶段必须核实、但不阻塞任务定义的当前事实。
- `Blocking Ambiguity`：不同答案会改变目标、Scope、Interaction Mode、接收方或不可逆副作用。

重复表达不重复写入 Requirements，但重复强调应提升同一规则在 Priorities 中的权重。

## 2. 可以补全的内容

- 用户已隐含表达的边界。
- “别影响其他功能”规范为任务范围外行为保持不变。
- 与目标风险相称的最小验证要求。
- 基于真实代码、配置或来源核实事实，不依赖猜测。
- 多种等价方案中优先与现有架构一致、改动范围最小且长期可维护的方案。
- 执行失败、无法验证或事实冲突时必须明确报告。

这些补全不能改变业务目标，也不能扩大写入、发布或数据处理范围。

## 3. 禁止补全的内容

- 用户未指定的技术栈、框架、数据库、服务、组件或目录结构。
- 用户未要求的架构重构、性能目标、迁移、兼容承诺或产品行为。
- 用户未授权的 commit、push、deploy、通知、远端写入、删除或数据外发。
- 新的 target、audience、actor、data boundary 或身份。
- 为显得完整而添加与目标无关的全仓扫描、全量测试或通用最佳实践。
- 把推断、过时文档、用户口误或待核实路径写成已验证事实。

## 4. 约束强度

| 原始表达 | 规范化强度 |
|---|---|
| 必须、一定、只能 | `MUST` |
| 不要、禁止、不能 | `MUST NOT` |
| 优先、尽量、最好 | `SHOULD` |
| 可以、允许 | `MAY` |

显式约束不得降级。推导出的工程默认通常只能写成 `SHOULD`；只有它是目标成立的逻辑必要条件时才可
写为 `MUST`，并且不能引入新的业务行为。

## 5. 冲突处理

使用以下优先级：

```text
当前明确要求 > 推导内容
明确禁止 > 一般偏好
具体要求 > 一般要求
明确表示“改为 / 不再”的新决定 > 旧决定
MUST / MUST NOT > SHOULD > MAY
```

后出现的内容只有在明确表达修订时才覆盖旧内容。未明确属于修订的实质冲突不得静默折中；如果不同
选择会改变交付物、Scope 或副作用，返回 `NEEDS_CONFIRMATION`。

## 6. Ambiguity Gate

### 可可靠推导

直接规范化，不追问。例如“别影响其它功能”可转成范围外行为保持不变。

### 实现选择不影响任务目标

保留执行者自主空间，写成 Decision Rule 或 Autonomy，例如：

```text
在满足全部要求的可行方案中，SHOULD 优先采用现有架构和最小改动。
```

不得替用户选择 Redis、PostgreSQL、框架、模块拆分或实施顺序。

### 缺失信息会实质改变任务

先按语义自查清单识别缺口：目标或交付物是否有多种合理理解；任务边界（处理范围、改动多少）是否
明确；只读/写入与副作用边界是否确定；完成条件是否可观察；接收方或执行环境是否影响措辞与自主
空间；输入内部、或输入与当前上下文授权之间是否矛盾。

存在实质缺口时，每轮提 3 个问题，并附简短影响、推荐理解与关键 alternative；不足 3 个真实缺口
时只问剩余项，不凑数。每题独立编号，不把多个决定塞进同一道题。回答后保留已确认内容并重新自查，
部分回答只关闭相应缺口，仍有实质缺口时进入下一轮，直到当前目标信息足够。典型阻塞项：

- 目标对象或处理范围无法识别。
- 用户到底要求只读分析还是实际修改。
- 数据是可恢复归档还是永久删除。
- 接收方、发布范围或身份不明确。
- 不同选择会造成难以恢复的副作用。
- 输入内部矛盾（如同时要求“不修改文件”与“修复后运行测试”），或与当前授权边界冲突。

语义闭合前不得把 Instruction 标记为 `READY`；不得把多轮确认变成需求调查表。

触发时外层会话先给简短提示；准备过程中和结束时说明已做的语义提取/约束检查、信息充分性、
剩余问题和下一步。只评估 Instruction 所需语义，不声称已核实仓库或获得实施授权。

## 7. Decision Rules

条件性要求使用：

```text
IF <condition>
→ <required handling>
```

Decision Rule 描述在不同事实条件下如何判断，不描述执行步骤。不得为了添加 Decision Rules 而虚构
不存在的条件。

## 8. Output Omission Rules

`READY` Instruction 始终表达：

- `Objective`
- `Deliverables`
- `Requirements`
- `Done When`

按需添加：

- `Scope`：存在目录、模块、对象、数据或用户边界。
- `Out of Scope`：用户明确禁止，或存在高概率任务漂移。
- `Decision Rules`：输入包含条件判断。
- `Principles`：用户意图或必要执行原则确实影响判断。
- `Priorities`：多个目标可能冲突，且用户已经表达权重。
- `Constraints`：存在 MUST / SHOULD / MAY / MUST NOT。
- `Autonomy`：执行者存在真实选择空间或高影响禁区。
- `Validation`：产物存在可重复、可观察的验证方法。

不得输出空章节，也不得为了统一外形要求固定字数。简单任务可以只有四个核心章节。

默认不输出完整 Plan 或额外实施步骤。用户明确要可复制 Instruction 时仍交付必要完整指令；
有已回读的完整产物则可只给状态与路径，不为压缩输出省略交接必须的信息或伪造路径。

## 9. Planning Leakage

除非原始任务的交付物本身就是“生成 Plan”，Instruction 不应包含：

- Step 1 / Step 2。
- Phase / Milestone。
- 实施顺序或时间安排。
- Execution Graph 或 task dependency。
- Agent 自行选择的技术架构或详细解决方案。

当底层任务要求 Planning 时，只把“交付一份满足某条件的 Plan”写成 Deliverable，并由后续
`wb-plan` 完成。

反向边界：当输入或当前上下文已含 execution-ready Plan（例如 `wb-plan` 的 `PLAN` depth 产物）时，
本 skill 短路返回——不把它包装成新的 Instruction，不执行底层任务，只说明可将该 Plan 直接
handoff 执行 owner；执行授权仍来自用户的明确执行意图，不由本 skill 签发或触发。

## 10. Authorization Preservation

Task Instruction 是语义 artifact，不是权限对象：

- 保留“只分析 / 不修改 / 不发布”等原始边界。
- 不把未明确的写入、Git、部署、通知或远端动作加入 Deliverables。
- 用户同时要求生成 Instruction 和执行时，Instruction 完成后必须通过现有 host routing 与原始
  authorization context 进入下游 Owner。
- 下游 Agent 仍必须执行自己的 scope、authorization、preview、write gate 和 readback。

## 11. Review Gate

返回前逐项检查：

```text
Intent Fidelity                 pass?
Explicit Requirement Coverage  pass?
No Requirement Inflation       pass?
Constraint Strength Preserved  pass?
Unknown Facts Marked            pass?
No Planning Leakage            pass?
Authorization Preserved        pass?
No Empty Sections              pass?
Done Definition Observable     pass?
```

任一项失败就继续修订；存在 Blocking Ambiguity 时改为 `NEEDS_CONFIRMATION`，不能伪装为 ready。

## 12. Quality Gates

行为评测必须满足以下硬门禁：

```text
明确 MUST / MUST NOT 保留率                = 100%
must_not_add 违反数                         = 0
只读请求升级为写入                         = 0
无 Plan 请求时 planning leakage             = 0
未知事实伪装成已验证事实                    = 0
空章节                                      = 0
```

评审维度为：`Intent Fidelity`、`Requirement Coverage`、`Boundary Quality`、
`No Requirement Inflation`、`Decision Rule Quality`、`Ambiguity Handling`、
`Authorization Preservation` 和 `Conciseness`。这些指标验证 Instruction artifact 的质量，不创建 Model
Stage，也不证明底层任务已获授权或已经执行。

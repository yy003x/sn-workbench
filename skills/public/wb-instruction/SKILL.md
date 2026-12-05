---
name: wb-instruction
description: "Turn a short, informal, or fragmented task request into a faithful, bounded Task Instruction that another AI agent can act on. Use when the requested deliverable is the instruction itself; not for solution design, implementation planning, Skill lifecycle changes, or task execution."
metadata:
  short-description: "将口语任务整理成可直接执行的任务指令"
  category: public
---

# wb-instruction Skill

## 概览

`wb-instruction` 是一次性 Task Instruction artifact 的唯一业务 owner。它把用户口语化、零散或不够
规范的任务描述整理成忠实、完整、有边界、可直接交给另一个 AI Agent 的执行语义契约，只回答：

```text
Agent 要做什么？交付什么？范围和约束是什么？什么算完成？
```

它不回答“应该采用什么方案或按什么顺序实现”，不修改目标对象，也不产生执行授权：

```text
Task Instruction != Plan
Task Instruction != Execution Grant
Task Instruction != Implementation
```

`Status: READY` 只表示任务语义已完整，不代表写入、提交、发布或远程操作已经获授权。

## 触发与边界

以下请求使用本 skill：

- 用户显式调用 `$wb-instruction`、`/wb-instruction` 或 `skill: wb-instruction`。
- 用户明确要求把一段任务描述整理、规范化或改写成给另一个 AI Agent 使用的 Task Instruction。
- 当前交付物只是 Instruction Artifact；即使底层任务以后会修改代码、仓库或 Skill，本轮也
  只生成指令，不执行底层任务。

以下请求不使用本 skill：

- 要讨论做法、判断取舍、设计架构或生成执行计划：交给 `wb-plan`。
- 要设计、修改或验证 Skill source、Stage、schema、prompt 或 routing：交给当前 Host 可用的 Skill
  lifecycle owner；但“只把这件事整理成 Task Instruction，不修改”仍由本 skill 承接。
- 要解释、诊断或 review repository：交给 `wb-repo`。
- 要实际实现、修复或执行验证：交给 `wb-work`。
- 要优化可复用 System Prompt、Agent Persona 或长期运行策略：按真实业务对象交给 planning 或 Skill
  lifecycle owner，不把它们伪装成一次性任务指令。

## 引用路由

- 解析输入、补全边界、处理冲突、约束强度、输出省略和 Review Gate：
  [references/instruction-contract.md](references/instruction-contract.md)。
- 正例、反例和相邻 Owner 分界：[references/examples.md](references/examples.md)。
- 行为评测夹具：[references/evaluation-cases.json](references/evaluation-cases.json)。

## 输入契约

逻辑输入包括：

- `source_request`（required）：用户原始任务描述。
- `relevant_context`（optional）：只包含会改变任务含义的当前对话信息。
- `known_target_context`（optional）：已经明确的 project、repo、目录、模块、对象或接收方。
- `output_preferences`（optional）：语言、长度、格式或复制使用偏好。

这是人读输入契约，不创建 RPC envelope。默认保留用户语言；当前上下文中的授权只用于防止语义升级，
不得被复制成新的 execution grant。

## Workflow

触发后先用 1–2 句说明正在使用 `wb-instruction`、要规范的任务和本轮不执行底层工作。
自动检查目标语义是否充分，不等待用户要求“信息不够就问”。每轮提 3 个问题；不足 3 个真实缺口
时只问剩余项，不凑数；每题独立编号并给简短影响与推荐。回答后保留已确认内容、重新检查剩余缺口，
部分回答不算全部闭合，直到当前 Instruction 目标信息足够。

过程和完成时简短说明已提取/核对的目标、范围、禁止项、充分性和剩余问题；不输出完整 Plan，也不
把语义 READY 说成已经核实仓库或获准实施。用户明确请求可复制 Instruction 时仍交付完整指令，
但不附加实施计划；已有可读产物时给路径和状态即可，不能伪造保存路径或用摘要代替必要交接信息。

在当前主线程自适应执行：

```text
resolve → extract → normalize → clarify? → compose → review → result
```

1. `resolve`：确认用户当前要的是 Instruction Artifact，而不是 Design、Plan 或实际执行；发现输入或
   当前上下文已含 execution-ready Plan（如 `wb-plan` 的 `PLAN` depth 产物）时短路返回，不包装、
   不执行。
2. `extract`：提取 Objective、Deliverables、Scope、禁止项、条件规则、优先级、未知事实和副作用边界。
3. `normalize`：去重但保留强调，将条件转成 IF/THEN，并保持 MUST / SHOULD / MAY / MUST NOT 强度。
4. `clarify`：先对提取结果做语义自查，识别会实质改变任务的缺口——目标或交付物存在多种合理理解、
   任务边界（处理范围、改动多少）不明确、只读/写入或副作用边界未定、完成条件不可观察、接收方或
   执行环境会影响措辞、输入内部或与当前授权存在矛盾。存在时以“问题 + 推荐理解 + 关键
   alternative”每轮提 3 个问题，不足 3 个不凑数；用户回答后更新理解并重新自查，语义闭合前不进入 compose。
   不扫描 repository，不把可从输入可靠推导的细节变成问题。
5. `compose`：只输出有实际内容的章节，不为模板完整制造信息。
6. `review`：检查忠实性、需求膨胀、未知事实、授权升级、Planning leakage 和完成条件。
7. `result`：返回 `READY` Instruction，或 `NEEDS_CONFIRMATION` 与本轮 Blocking Questions；到此停止。

这些只是逻辑阶段，不登记 `wb-instruction.*` Stage，也不要求任何专用 subagent、model dispatcher
或 headless runtime。

## 核心规则

- 允许补全执行契约，不允许创造新的业务需求。
- 用户明确事实与要求优先；推导出的通用工程原则通常只能写成 `SHOULD`。
- 未核实的 repository、目录、接口、配置或当前实现不能写成事实，应要求执行 Agent 在行动前核实。
- 有多种实现方式但不改变任务目标时，只给选择原则，例如优先现有架构与最小改动，不替用户设计方案。
- 条件性描述写成 `IF <condition> → <required handling>`，不得改写成 Step、Phase 或实施顺序。
- “只分析 / 不修改”必须保持只读；Instruction 不得扩大原始 interaction mode、target、audience、
  data boundary 或 side effects。
- 用户已经提供高质量 Instruction 时只做最小规范化，不为了显得有产出而改写语义。
- 追问是语义确认，不是方案补全：问题针对用户意图的多种理解、边界与矛盾，以“推荐理解 +
  alternative”让用户一句话闭合；不从仓库现状、外部事实或通用工程偏好生成必问项。
- 输入或当前上下文已含 execution-ready Plan（如 `wb-plan` 的 `PLAN` depth 产物）时不生成竞争
  Instruction：短路返回说明可将该 Plan 直接 handoff 执行 owner；执行授权仍来自用户的明确执行
  意图，不由本 skill 签发或触发。

详细补全白名单、禁止项、冲突优先级和约束强度见 `references/instruction-contract.md`。

## 输出契约

无阻塞项时输出：

```markdown
# Task Instruction

Status: READY

## Objective

## Deliverables

## Requirements

## Done When
```

`Objective / Deliverables / Requirements / Done When` 的语义必须存在。`Scope / Out of Scope / Decision
Rules / Principles / Priorities / Constraints / Autonomy / Validation` 只在有实际内容时加入；不得输出空章节。

存在实质阻塞时输出：

```markdown
# Task Instruction

Status: NEEDS_CONFIRMATION

## Confirmed Understanding

...

## Blocking Questions

1. <本轮最高价值缺口，说明影响与推荐>
2. <第二个真实缺口，如有>
3. <第三个真实缺口，如有>
```

此时不得把部分草稿标记为 `READY`，也不得连续抛出需求调查表。

## Handoff

- 只要求 Instruction 时，在当前回复交付完整 artifact 后结束。
- 上游已交付 execution-ready Plan 时不生成竞争 Instruction，直接说明 handoff 执行 owner；是否
  开始执行由用户明确发起，本 skill 不代为触发。
- 同时要求“整理并执行”时，本 skill 只完成 Instruction；随后由现有 host routing 按底层业务对象顺序
  handoff，且必须继续使用原始 authorization context。Instruction 本身不签发授权。
- 底层任务需要先设计或规划时，Instruction 可以把“产出 Design/Plan”写成 Deliverable，但不得在本
  skill 内生成该 Design/Plan。

## 安全边界

- 默认只读取当前输入和相关有界对话，不自动扫描 repository 或查询外部事实。
- 不修改代码、配置、Skill、业务数据或运行状态，不执行 tests、deploy、Git 或远端写入。
- 不复制 secret、token、cookie、private key、完整 JWT、账号密码或不必要个人信息。
- 不把 Instruction 当作 sandbox、ACL、execution grant 或完成底层任务的证据。

## 验证

修改本 skill 后运行：

```bash
python3 -m unittest discover -s <wb-instruction-dir>/tests -p 'test_*.py'
```

Host 集成了 routing 或额外治理门禁时，再由 Host 对本 Skill 运行相应 regression 和 validation；这些
增强不是本 Skill 正确执行的依赖。

## 完成标准

- `READY` 产物不依赖原始对话即可表达目标、交付物、边界、要求和完成条件。
- 明确 MUST / MUST NOT、只读模式、禁止项和用户优先级没有被弱化或升级。
- 没有新业务需求、技术方案、Execution Graph、未知事实伪装或授权扩大。
- 简单任务保持简洁；阻塞任务每轮提 3 个问题，不足 3 个不凑数，持续到语义闭合。
- 返回 Instruction 后停止，不执行底层任务。

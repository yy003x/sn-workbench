---
name: sn-finalize
description: "Turn evidence from a substantive task into a redacted, versioned TaskOutcome and recover partial closeout safely. Use after execution or for later outcome feedback; do not execute unfinished work, deliver Git changes, or invent evidence."
metadata:
  short-description: "任务证据收口、结果记录与部分恢复"
  category: workbench
---

# sn-finalize

`sn-finalize` 是通用任务收尾 owner。它把调用方提供的目标、实际动作、验证、产物与副作用回读
整理为 `task-outcome/v1`，并在结果不完整时给出可恢复 checkpoint。核心不假定特定仓库、项目目录、
AI 宿主、session runtime 或持久化实现；没有 adapter 时，返回通过校验的 TaskOutcome 就是完整结果。

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-finalize.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 何时使用

- 一个有实质产物或副作用的任务已经成功、部分完成、失败或被阻断，需要证据化收口。
- 用户对先前结果补充了完成度、满意度或问题，需要更新同一 outcome。
- 前一次收尾在写入或回读中断，需要从 receipt/checkpoint 恢复。
- 上游 workflow 明确把 `finalize` 作为最后一个业务步骤。
- 周期治理通过公开宿主 adapter 导出已结束 Session 的最小证据，生成脱敏 `SessionDigest/v1`，并把
  可恢复的宿主 archive receipt 交给索引 owner；不把 raw transcript 写入仓库。

以下情况不使用：轻量问答、尚未执行的计划、继续实现剩余工作、Git 提交或发布、学习候选选择、
保存完整对话或工具日志。上述对象分别留给当前业务 owner、Git/发布 owner 或学习 owner。

## 输入

调用方提供与当前任务直接相关的最小事实集：

- 稳定的任务 identity、目标、scope 和可选的幂等 identity；
- 用户明确预期或可追溯的目标推导，以及验收状态；
- 实际动作、产物、验证、外部副作用、readback 与失败码；
- 当前授权边界；它只用于描述已执行事实，不由本 Skill 签发或扩大；
- 可选的旧 TaskOutcome、持久化 receipt 或用户后续反馈。

缺少证据时使用 `unknown` 或 `not_evaluated`。不得用模型自评补造用户反馈、命令结果、路由、授权、
commit、readback 或外部状态。只选择当前任务拥有的事实，不能把同一工作区的其它改动归入本任务。

## 输出

输出必须满足 [`schemas/task-outcome.schema.json`](schemas/task-outcome.schema.json)，主要包含：

- `identity`、`objective`、`scope` 与脱敏后的 `inputs[]`；
- 分离的 `status`、`expectation`、`feedback`，防止 Agent 判断覆盖用户反馈；
- 带证据成熟度的 `evidence[]`、真实 `actions[]`、`artifacts[]` 和 `side_effects[]`；
- `recovery` checkpoint，明确已完成、待完成、是否可安全重试与重试前 readback；
- `receipt`，记录输入 identity、校验结果、未完成项与 adapter 写入结果。

字段语义见 [`references/closeout-contract.md`](references/closeout-contract.md)，partial/failed/blocked
恢复规则见 [`references/recovery-contract.md`](references/recovery-contract.md)。

## 流程

1. **Resolve**：只绑定一个明确 task identity；无法从输入或 adapter receipt 唯一确定时 fail closed。
2. **Prepare**：按来源收集证据并脱敏，区分 `confirmed`、`inferred` 与 `unknown`。
3. **Assess**：分别判断验收满足度、任务状态和用户反馈，不用其中一个维度覆盖另一个。
4. **Produce**：构造 `task-outcome/v1`；任何不成功状态都必须形成具体 recovery checkpoint。
5. **Validate**：运行 Skill-local validator；未知字段和相互矛盾的恢复状态 fail closed。
6. **Persist（可选）**：仅当宿主显式提供 closeout store adapter 且继承的授权覆盖目标时写入。
7. **Read back**：比较 outcome identity、内容 digest 与 adapter receipt；不一致视为 partial side effect。
8. **Result**：返回 outcome、验证结论、adapter receipt（若有）、未完成项和下一安全动作。

## 可选 adapter

宿主可以显式注入以下能力，但它们不是核心正确性的前提：

- `closeout.store`：按 task identity 原子 upsert outcome，并返回 target、digest 与 readback receipt；
- `closeout.feedback`：定位一个既有 outcome，保留原判断并追加/更新用户反馈；
- `closeout.learning_link`：只写 learning owner 声明的最小 link/resolution namespace；
- `closeout.source_lookup`：只读检索允许的历史证据。
- `closeout.session_export`：通过宿主公开 CLI/API 枚举和读取 Session；私有 rollout/storage 路径不是
  正式 source contract。宿主支持 archive 时，只有已结束 Session 可在既有授权内归档并回读。每项
  archive 必须先绑定具体 Session 和写前状态；任何 returncode/readback 失败都保留摘要及失败 receipt，
  进入 `errors` 并阻断下游索引与学习。已回读成功的归档在重试时复用，不重复 mutation。历史
  `backfill-codex` 仅是显式路径迁移入口，必须同时提供 `--codex-home` 与 `--sn-runs-root`，不会成为
  定时学习的数据源。Session 读取使用公开的 metadata read 与有界 `thread/turns/list`，不做已弃用的
  full-history hydration；摘要只保留最近完成结果中的重点片段。

adapter 必须声明 capability、target 和幂等语义。缺失 adapter 时返回内存/文件输出给调用方；不能猜测
目录、私有模块或宿主命令。adapter 不得改写业务状态、授权和 completion semantics。

## 副作用与授权

- 核心生成和校验是只读计算；只有调用方显式请求持久化且已有授权时才调用 adapter。
- 路由命中、加载本 Skill、`status=success` 或 adapter 可用都不产生写授权。
- 不执行剩余实现，不暂存或提交 Git，不 push，不发布，不删除任务产物，不保存 secret、图片、diff、
  完整 transcript 或原始工具日志。
- 更新既有 outcome 时必须匹配 stable task identity；“最近一条”不能替代唯一绑定。

## 幂等、失败与恢复

- 使用调用方 task identity 与规范化输入 digest 作为幂等依据；同 identity、同 digest 的重试应 no-op。
- `invalid_input`：schema、identity 或关键枚举无效，未产生写入。
- `blocked_dependency`：要求的 adapter/证据不可用，返回 checkpoint，不伪造持久化成功。
- `validation_failed`：outcome 未通过本地 validator，不得进入 adapter。
- `partial_side_effect`：adapter 写入结果未知或 readback 不一致；先 readback，再决定继续或人工处理。
- `execution_failed`：确定未写入，可在输入与授权仍有效时按同一 identity 重试。

不得把“命令已启动”“adapter accepted”或只生成文件当作完成。完整恢复 contract 以
[`references/recovery-contract.md`](references/recovery-contract.md) 为准。

## 验证

```bash
.bin/agent_python -m skills.internal.sn-finalize.scripts.validate_outcome --input <task-outcome.json> --json
python3 -m py_compile scripts/validate_outcome.py
PYTHONPATH='' python3 -m unittest discover -s tests -p 'test_*.py'
```

脚本从自身位置解析 schema，可将整个 Skill 复制到任意临时目录后运行，不依赖调用 cwd。

## 完成信号

- TaskOutcome 通过 Skill-local validator，且没有未标注的未知事实。
- `success` 没有待执行步骤或未知副作用；其它状态具有非空 checkpoint 与明确下一动作。
- 每个已声明副作用都有 `applied|not_applied|unknown` 状态；`unknown` 带 readback 计划且禁止盲目重放。
- 若调用了 adapter，receipt 与 readback 的 identity/digest 一致；否则明确 `adapter.status=not_requested`。
- 最终只报告脱敏 outcome、验证、实际副作用、未完成项和剩余风险。

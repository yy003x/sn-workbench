---
name: wb-work
description: "Execute authorized local implementation, repair, and validation from one ready Plan or a bounded, closed task brief in the current conversation. Check readiness, clarify material gaps, and continue within the original authorization. Not for Skill lifecycle changes, planning/design ownership, Git delivery, managed domain data, or finalization."
metadata:
  short-description: "本地实现、修复与真实验证"
  category: public
---

# wb-work Skill

## 概览

`wb-work` 是本地实现的唯一业务 owner，负责代码与文件修改、已定位问题的修复，以及 tests、lint、build、smoke 等真实验证。

它消费用户目标、唯一执行依据（ready Plan 或闭合任务说明）和当前只读证据。根因尚不清楚时先交给
`wb-repo mode=diagnose`；讨论、决策、设计或规划边界未确定时先交给 `wb-plan`。业务对象本身是
Skill 时交给当前 Host 的 Skill lifecycle owner，不产生第二份 implementation plan。

已授权上游可以交接冻结的精确变更计划：只能修改其中的目标，保护既存脏改，不隐式 commit 或 push。
调用方需要机器回读时，返回实际目标的前后 SHA-256、验证结果和未完成项；上游的候选判断及状态解析
仍归上游 owner，不要求安装某个内部学习系统。

## 模式

- `implement`：落实已明确的小改动或已确认设计。
- `repair`：修复已有证据支持的根因；不是重新做开放式诊断。
- `validate`：运行真实验证并解释结果；默认不修改目标文件，只有用户要求修复失败时才切换到 `repair`。

## 执行准备与交互

被触发后先用 1–2 句说明正在使用 `wb-work`、当前目标和将做的准备检查；不要先输出完整计划。
自动检查信息是否足够，不等待用户再次询问“上下文是否足够”。准备状态分开表达：

- 信息：目标、当前证据、修改范围、禁止项、重大决定和验收方式是否闭合。
- 授权：当前用户意图或可验证的上游 handoff 是否覆盖实施；准备好不产生执行授权。
- 环境：当前可以实施和验证到哪一步；能开始修改不等于真实环境验收已通过。

先读取可自行取得的事实；普通实现细节按现有约定处理。仍有会改变目标、范围、兼容、安全或验收的
实质缺口时，每轮提 3 个问题；只剩 1–2 个真实缺口时只问剩余项，不凑数。问题编号、彼此独立，
各附简短影响和推荐；不能把多项选择塞成一道题。用户回答后保留已确认内容，重新检查并继续追问，
直到当前目标的信息足够；部分回答不等于其余问题已解决，不重复询问已闭合项。

只要求“准备好、先别改”时只做非变更准备，简短报告已检查什么、信息是否足够、未改动及剩余环境限制。
已授权执行时，缺口闭合后提示“已核对……，信息足够，接下来实施并验证”，随即继续，不停在 READY
等待用户再说一次执行。只读“继续”不升级授权；补充回答也不自动授权新目标或额外副作用。
环境问题先尝试授权内的安全替代，不能用无关问题代替 blocker，也不擅自安装依赖或扩大系统权限。

### 唯一执行依据

- **已有 Plan**：完整读取并校验当前唯一 Plan，回读目标仓库和证据；不要再调用 `wb-instruction`
  包装指令，也不把摘要当完整计划。事实冲突只暂停受影响部分并交回原 planning owner 原位修订。
- **无 Plan 的简单明确任务**：在当前会话收敛闭合任务说明，包含目标、证据引用、修改边界、禁止项、
  已定方案、验收和授权来源；不强制生成正式 Plan、文件或第二份 Instruction。
- **仍需重大设计或复杂依赖规划**：交给 planning owner 补齐；若原请求已含实施，Host 保留原授权
  并在规划闭合后继续执行，不要求用户搬运指令。不存在自动 handoff 能力时明确说明，不能伪称已交接。

闭合任务说明只整理已确定内容，不替代规划 owner 做重大决策。跨会话不能依赖“刚才讨论的内容”，
必须提供接收方可读的完整执行依据；恢复前重新核实文件、规则、授权和证据是否漂移。

过程和最终回复以简短状态为默认：做过的检查/变更、准备或完成状态、必要证据/路径、剩余问题和下一步。
不重复贴出完整 Plan 或 task graph；用户明确要求全文时才展开。少输出不降低实际验证和回读要求；
机器 JSON/receipt 保持原格式，用户提示由外层会话单独展示。

## Workflow

1. `resolve`：确认目标、mode、仓库、task-owned 文件、明确授权和兼容意图；计划驱动任务确认只有一份
   `wb-plan` source of truth。历史 design artifact 只作只读证据，不恢复旧 lifecycle；review recommendation、数字分数或 review sidecar 不属于执行门禁。先查看 `git status --short`，保护无关脏改。
2. `prepare`：按“执行准备与交互”完成充分性检查与必要追问，读取最小必要代码、配置、规则、设计和 evidence；把“不要兼容旧版 / 直接覆盖 / 只保留当前方案”等明确表述记为负向验收条件；复杂任务给紧凑 Execution Preview，简单明确任务直接继续。
3. `produce`：形成最小补丁或验证命令，检查是否真的需要新增文件、依赖、抽象、配置、wrapper 或兼容层；不得用未获授权的兼容设计抵消用户的负向验收条件。
4. `apply`：在授权范围内修改文件或执行命令；`validate` 没有修复授权时省略文件写入。
5. `review`：根据 task-owned 文件、目标 repository 的测试入口和风险选择最小必要验证，并回读实际
   diff。复杂或高回归风险改动可交给 `wb-repo mode=review` 做独立只读审查，发现问题后修正并重验。
6. `result`：返回实际变更、验证命令与结果、未验证项和剩余风险；不创建或回写历史 design contract。
   Host 可以把该结果交给自己的 audit/finalization 能力，但这不是本 Skill 正确完成的依赖。

这是人读执行约定，不创建 Workflow Manifest 或中央阶段编排器。多任务 Plan 可以选择输出一个可移植
progress receipt，把批次作为恢复和观测边界，而不是人工确认边界。

## Owner 边界

- `wb-repo`：仓库理解、证据收集、诊断、健康检查、diff review 和验证命令发现。
- `wb-plan`：非 Skill 任务的 Discussion、Decision、Design 与唯一 Execution Plan。
- 当前 Host 的 Skill lifecycle owner：Skill 的 design/create/modify/review/evolve/validate 与 source 写入。
- `wb-work`：实现、修复与真实验证。
- Git owner：暂存、commit message、commit 和其它 Git delivery。
- Host finalization：可选的 TaskRecord、审计与任务收尾。

由 manager 管理的领域写入仍归目标 repository 声明的 owner，例如知识资产、规则文件、Git、远端
系统或 Skill source lifecycle。历史设计 artifact 由 `wb-repo` 只读检查。`wb-work` 可以修改这些 owner
的实现代码，但不绕过其正式数据入口。

## 引用路由

- 实现与最小性：`references/execution.md`。
- 失败修复与停止条件：`references/failure-recovery.md`。
- 验证选择与报告：`references/validation.md`。
- 多任务批次、receipt 与安全恢复：`references/batch-execution.md`。
- 准备、追问、授权延续与精简反馈的行为用例：`references/interaction-cases.json`。

## Model Stage

当前没有 `wb-work.*` Model Stage。当前 host agent 直接使用本地工具完成实现；确定性文件
写入和验证命令不是 Model Stage。只有出现输入闭合、上下文损失可控、输出可确定性验证且
需要独立执行策略的稳定模型任务时才登记；是否使用模型扩展由 Host 决定，不以数字评分作为执行
权限。

## 安全边界

- 不扩大用户授权，不覆盖或回滚无关改动。
- 删除、远端写入、权限扩大、批量迁移、历史改写和正式发布必须匹配当前执行授权域及项目 contract；已明确覆盖时执行机器门禁后连续完成，不重复对话确认，超出时停止。
- 不在回复、日志、设计或提交信息中暴露 secret。
- 验证失败不能伪装为成功；既有失败与本轮引入失败分开报告。

## 验证

对本轮 task-owned 文件运行目标 repository 自己声明的最小必要 tests、lint、build 或 smoke，并回读
diff。只有用户明确要求仓库级验收、CI 或发布门禁时才运行目标 repository 的全量验证入口。

多任务 progress receipt 可使用随 Skill 提供的只读校验器：

```bash
python3 <wb-work-dir>/scripts/validate_progress.py <progress.json> --json
```

## 脚本依赖

- Skill-local scripts：`scripts/validate_progress.py`，只读校验可选的 `wb-work-progress/v1`。
- Root shared scripts：无；验证使用目标 repository 已有测试/build 入口。
- External tools/env：由目标项目和实际验证命令决定。

## 完成标准

最终回复列出 task-owned 变更、实际验证及结果、未运行项和剩余风险；多任务执行还要给出稳定
`plan_digest`、逐 task 状态和阻断链。任务引用当前唯一 Plan 或闭合任务说明；只有明确 legacy run 才
提供旧 `design_path` 与 align evidence。

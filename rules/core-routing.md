# 输入路由规则

每轮交互模式先于任务类型：先判断 interaction mode 和执行授权域，再判断任务类型。事实不清先读 canonical source；只有缺失答案会实质改变 scope、target、audience/actor、数据边界、副作用或验收时才澄清。

宿主仅使用当前发布的 Skill。`control_plane.projections.retired_skills` 中的身份保留源码、后台命令和历史记录。日常会话直接交给宿主处理。下列匹配、续接、交接和自动收尾仅适用于已经发布且通过作用域检查的目标。

## 入口优先级

1. 用户只显式点名一个已注册、非内部且在当前 project/Agent 加载面的 `$skill`：直达该 skill，由它执行反触发与边界自检；否则交给当前有效的兜底入口。
2. 输入经 Unicode NFKC、大小写、空白和句末标点归一化后，完整命中 `configs/skills.yaml#control_plane.routing` 的全局唯一短语，且通过 target policy：直达映射 owner；否则交给当前有效的兜底入口。
3. 已有 active workflow/pending handoff 且当前输入是有效 continuation：恢复原 owner。
4. 未命中、仅子串命中、多个显式 skill 或复合意图：若已发布 `sn-chat` 则进入 semantic 分流，未发布时由宿主直接处理；Scoped/Gated Skill 在模型看到候选前完成 project/object gate。
4. 输入长度不参与直达判断；`sn-model` 是内部模型分发底座，不是业务路由目标。

Workbench API 会在提交 turn 前执行同一确定性 router，并把 direct 或宿主处理结果作为 provider 路由上下文传入；History/API 展示仍还原用户原文。CLI 可用 `--project` 和重复的 `--available-skill` 复现 scope-aware 判定。路由只选择 owner，不产生执行授权。

## 发布时的意图映射

发布时按已发布的成员展示下列意图；内部按业务对象和 owner contract 分工。`sn-finalize` 是实质任务的自动收口 owner，不作为第七类用户入口。

| 用户表达 | 系统内部 |
|---|---|
| 问、查、了解 | `sn-chat` → `wb-repo` / `sn-knowledge` / `wb-research` |
| 讨论、判断、设计、规划 | 当前交付物只是 Task Instruction→`wb-instruction`；非 Skill 的 discussion/decision/design/planning→`wb-plan`；业务对象是 Workbench Skill→`sn-create-skill` |
| 做、改、修、验证 | `wb-work` |
| 看运行、停止、恢复 | `sn-cli-ops` |
| 提交 | `wb-git` |
| 复盘、优化自己 | 普通复盘由 `sn-chat` 承接；learning governance / active continuation 进入 `sn-learning` |

六类映射与显示顺序由 `configs/skills.yaml#control_plane.routing.intent_families` 提供机器事实；`apps/agent/conf/skill-routing.yaml` 只是 generated compatibility artifact。

## 授权模式

| mode | 触发 | 允许 | 禁止 |
|---|---|---|---|
| `review-only` | review、审查、看是否合理 | 读文件、看 diff、列风险 | 写文件、提交 |
| `discovery-only` | 查现状、确认实现、盘点 | 读本地事实、列未知项 | 修改文件、直接决策 |
| `proposal-only` | 方案、架构、规则、memory、数据边界讨论 | 给选项、影响范围、拟改文件；明确要求时写 pending/draft | 创建最终产物、自动实现 |
| `execution` | 执行、修改、实现、落地、完成、发布、发送、运行 workflow | 在执行授权域内写入、调用、owner handoff、验证、回读和收尾 | 超出授权域、绕过 contract 门禁、混入无关改动 |

`rules/`、`memory/`、`knowledge/`、project scope、fact owner 和长期 Agent 行为默认 `proposal-only`；用户明确要求执行相应规则、设计、学习或数据 workflow 后进入 `execution`，不再逐文件二次确认。后续只说“继续”只有在有效 execution grant 可回读且 project/scope/risk 未变化时才延续既有授权域；它不产生新授权。

## 任务类型

| 类型 | 处理方式 |
|---|---|
| 轻量问答、路径解释、triage | `sn-chat` 简短回答或选择唯一 owner；事实不清先查本地来源。 |
| 全仓功能、服务、用法理解 | `wb-repo mode=context workflow=understand`，先文档与代码事实，再生成证据化报告。 |
| 已知文档/代码定点读取 | `wb-repo mode=context workflow=read-doc|explain-code`。 |
| 未知位置的本地事实或 KB 检索 | `sn-knowledge mode=search`，回读 source 后回答。 |
| 外部当前事实 | `wb-research` 查证来源，说明时间和边界。 |
| 把口语化、零散任务整理成给另一 Agent 的 Task Instruction | `wb-instruction` 只整理 Objective、Deliverables、边界、规则和 Done When；不生成 Plan、不执行，也不产生 execution grant。底层任务涉及 Skill 不改变本轮 artifact owner。 |
| 非 Skill 的讨论、技术判断、设计、模糊想法、需求澄清、任务拆解和 Plan | `wb-plan` 自动选择 DISCUSS / DECIDE / DESIGN / PLAN output depth；只交付当前深度产物，不实施或执行最终 Verify。 |
| bug、失败、异常、质量风险 | `wb-repo mode=diagnose|health` 定位根因和影响面；有修复授权时连续转 `wb-work mode=repair`。 |
| 设计、创建、修改、审查、改名、废弃或演进 Workbench Skill（含 Stage/schema/prompt/routing/subagent policy） | `sn-create-skill` 作为 Skill lifecycle 唯一 owner；同步 source、配置、测试、索引与验证。 |
| 历史 `documents/designs/**` artifact | 由 `wb-repo` 只读 list/read/inspect/doctor；不恢复旧 workflow，不修改历史 metadata。 |
| 执行、改文件、修复、跑命令、验证 | `wb-work mode=implement|repair|validate`，只处理执行授权域。 |
| Git 暂存、提交、提交信息、提交边界 | `wb-git` 按当前执行授权域处理，不混入无关改动。 |
| 明确的 sn-cli Session/Run/Tmux/Runtime/Profile/Result/Events/Server 或 Workbench 服务运行态 | `sn-cli-ops` 校验对象、状态路径和运行证据；泛“会话/session”不得触发。 |
| 任务收尾、验证摘要、文件清单 | 实质 owner 生成最小 `WB_OWNER_RESULT_V1` 回执，由 `sn-finalize` 自动核对证据并写入唯一脱敏 TaskRecord。 |
| 自我优化、学习候选、长期资产晋升 | 普通讨论保持 `sn-chat` 只读；明确 governance exact phrase、`$sn-learning`、active continuation 或授权 learning workflow 时进入 `sn-learning`。 |
| 项目历史数据盘点、归档预览、lifecycle 状态 | 精确只读短语或显式维护入口进入 `sn-lifecycle`；泛“项目瘦身”咨询先由 `sn-chat`/`wb-plan` 澄清。 |

## 优先级

1. interaction mode 与执行授权域先于任务类型。
2. 本地事实和外部事实分开；外部可变事实需要查证来源。
3. 诊断与修复由不同 owner 负责；当前请求已含修复时可自动 handoff，不重复询问。
4. Git 写入归 `wb-git`；是否执行由当前授权域决定，不从其它 owner 身份推断。
5. 项目写入先解析 project id；无法解析必须失败。
6. 复合任务选择一个主 owner；同一 objective 内由 workflow 顺序交接下游 owner，不要求用户逐个选择。
7. 同一 objective 只有一个 primary planning owner 和一个 execution source of truth；handoff 后原 owner停止，不生成竞争 Plan。
8. 当前明确请求的交付物优先于底层任务对象：只生成 Task Instruction 时归 `wb-instruction`；只有直接要求设计、修改或验证 Skill 时才归 `sn-create-skill`。

## 实现归属

- 平台与功能域 Python 实现统一放 `apps/<id>/`；跨 app 平台底座是 `apps/workspace/` 顶层模块（`PLATFORM_BASE` 清单制），根级 validator/smoke 治理面在 `apps/workspace/cli/`。项目专属实现放 `<project>/<domain>/`（登记到 `apps/workspace/conf/workspace.yaml` 的 `project_code_packages`）或 `<project>/skills/<skill>/scripts/`。
- 根 `scripts/` 只放项目级 shell / 无扩展入口；共享 Python 命令放 `apps/<id>/` 内并经命令 id 暴露。
- 通用 Agent Runtime、Provider、Session、History 与 Runtime memory 归外部 Go `sn-cli`；Workbench 的业务 skill 通过 `sn-model` 统一分发模型 profile，通过 `sn-cli-ops` 操作运行态。
- Workbench 只保留 `apps/workspace/sn_cli.py` BFF、业务编排和独立的任务级语义 TaskRecord；TaskRecord 不读取或复制 Runtime 数据。
- 运行产物不得写入源资产目录。

# Workbench Chat Routing Policy

`sn-chat` 是语义兜底入口，不是所有请求的必经模型层。路由目标是：确定性请求直达，歧义请求只经过一次语义分流，并且每轮只有一个主 owner。

`interaction_mode` 与 execution grant 先于 owner 生效，只决定授权边界，不替代具体 owner；Host 侧
解析与 envelope 以 `apps/agent/chat_router.py` 及其契约测试为准，内部 `sn-chat` 只返回空的
`interaction_mode`，不持有授权策略。

宿主候选由 `configs/skills.yaml` 装配的发布清单决定。`control_plane.projections.retired_skills` 中的身份保留源码、后台命令和历史记录。日常会话直接交给宿主处理。下列匹配、续接、交接和自动收尾仅适用于已经发布且通过作用域检查的目标。

## 路由链路

1. 单个显式 `$skill` -> 目标已注册并通过 invocation/scope/authorization policy 时直达；显式调用不能绕过 gate。
2. 完整输入命中 `configs/skills.yaml#control_plane.routing` 的全局唯一短语 -> 通过 target policy 后按 `business|operator|migration` 直达。
3. active workflow continuation -> 只在确定性层未命中且当前输入确实延续时恢复原 owner。
4. 其它输入 -> 若已发布 `sn-chat` 则进入 `triage|clarify`，否则由宿主处理；semantic candidate 在模型前按 taxonomy、project scope 与 object gate 过滤。

确定性路由只做完整短语匹配，不做子串/词频计分；短输入不自动直达，长输入不因包含某个关键词而强制直达。短语在同一配置中归一化后必须全局唯一。Workbench API 在 turn 提交前执行该 router；直达、已发布的语义兜底或宿主处理决策都作为 provider 路由上下文传入，History 展示还原原始用户输入。路由结果只选择 owner，不能替代用户执行意图或产生新授权。

## Owner 选择原则

1. 先应用 `interaction_mode` 与 execution grant，再按用户需要的交付物选一个主 owner。
2. 显式点名的 skill 如果命中反触发，只说明边界并转交 canonical owner。
3. 先判断当前要求的交付物：如果只是给另一 Agent 使用的 Task Instruction，且本轮不要求设计、
   规划或执行底层任务，选择 `wb-instruction`。底层任务涉及 Workbench Skill 不改变这个 artifact owner。
4. 否则再判断业务对象是否为 Workbench Skill；是则其讨论、设计与审查统一选择 `wb-plan`，由其在
   需要落盘时 handoff 到 operator 面 `sn-create-skill` 执行生命周期变更；普通 discussion、
   decision、design、planning 同样统一选择 `wb-plan`。不要按“设计/plan”关键词区分 owner。
5. 全仓功能/服务/用法理解、已知路径定点读取、未知位置 KB 检索三者分开。
6. 当前实现盘点与失败根因分开；诊断和修复由不同 owner 负责，但同一执行目标可自动 handoff。
7. session 运行态操作与源码/配置执行分开；模型 transport 与业务 owner 分开。
8. 同一 project 的复合请求若明确先要计划、执行顺序或任务拆解，则选择唯一 planning owner；不能
   只因后续有多个交付物就要求用户选择 skill。跨 project、owner 并列或缺失答案会改变授权域时才追问。

## 已发布目标的选择

| 信号 | owner / mode |
|---|---|
| 普通 Q&A、路径说明、轻量状态问答、未命中或复合输入 | `sn-chat mode=answer/triage/clarify` |
| Review / Discovery / Proposal、本轮不要修改文件 | 保持只读授权，再按其它任务信号选 owner |
| 修改、实现、落地、完成、发布、发送、按方案改、运行 workflow、执行命令 | 进入 `execution`；复杂任务给紧凑 Execution Preview 后转 `wb-work mode=implement` 或相应主 owner，预览本身不是二次确认 gate |
| 已定位问题修复 | `wb-work mode=repair` |
| 跑测试、构建、格式化、验证当前修改 | `wb-work mode=validate` |
| 完整理解当前项目、看下项目实现了什么功能、提供什么服务、怎么使用 | `wb-repo mode=context workflow=understand` |
| 快速看项目结构、repo summary、入口和目录职责速览 | `wb-repo mode=context workflow=summary` |
| 已知路径文档读取、解释指定代码、只读 review、test discovery、docs triage | `wb-repo mode=context/review workflow=read-doc/explain-code/review/test-cmd/docs` |
| 已解析 project 内查询未知位置的 KB/索引事实 | `sn-knowledge mode=search`；无 project 或不在 allowlist 时先从候选集中排除 |
| 本地 KB ingest/index/sync、从 outputs 晋升、重建索引 | `sn-knowledge mode=sync` |
| bug、报错、测试/构建失败、接口/数据/UI 异常、复现与根因 | `wb-repo mode=diagnose` |
| 项目健康、质量风险、待完善项、周期性体检 | `wb-repo mode=health` |
| 外部最新事实、竞品、工具/API 现状、来源证据、教程材料 | `wb-research` |
| 把口语化、零散或不规范的任务描述整理成给另一 Agent 的 Task Instruction；当前产物仅为指令 | `wb-instruction`；保留目标、边界、约束和授权强度，不生成 Plan、不执行底层任务，不把 `READY` 当作 execution grant |
| 非 Skill 的一起讨论、技术判断、A/B 取舍、架构/API/模块设计、技术方案与实施规划 | `wb-plan`；owner 内自动选择 DISCUSS / DECIDE / DESIGN / PLAN depth，不实施、不部署、不执行最终 Verify |
| Workbench Skill 的设计、创建、修改、重构、审查、改名、废弃、Stage/schema/prompt/routing/subagent policy 与验证 | 讨论/设计→`wb-plan`；实施落盘由上游 owner handoff 到 operator 面 `sn-create-skill`（internal manager，不作为语义入口） |
| 只有外部调查、比较、事实研究和 Findings | `wb-research`；若调研服务于最终设计/规划，则 objective 仍归 `wb-plan` |
| resolved project 内未知位置的资料事实、索引召回与原文 search | `sn-knowledge search`；未解析 project 或不在 allowlist 时先于 LLM 排除 |
| 规则文件（路由/安全/learning 等）内容写入或删除 | 内容讨论/设计→`wb-plan`；落盘→`wb-work` 改实现 + `sn-rules` manager 安全写入 |
| 历史 `documents/designs/**` artifact 的 list/read/inspect/doctor | `wb-repo`；历史 metadata 原样保留，不恢复旧 controller |
| 明确的 sn-cli Session/Run/Tmux/Runtime/Profile/Result/Events/Server 或 Workbench API/GUI/background service | `sn-cli-ops`；泛“会话/session”不触发，且显式 `$sn-cli-ops` 不依赖 cwd/project |
| exact/explicit Git operator：git status/diff/add/commit、提交边界、commit message、暂存并提交 | `wb-git`；不进入 semantic pool |
| active owner 的多步骤任务结束、结果记录、验证摘要、完成度/满意度反馈 | owner 内部调用 `sn-finalize`；无 active owner 不做 semantic route |
| exact/explicit learning governance 或 active continuation：candidate list/show/approve/reject/promotion/doctor | `sn-learning`；普通复盘讨论不直接进入 internal service |
| exact/explicit maintenance：预览可归档数据、扫描项目历史数据、查看项目瘦身状态、已确认 archive/restore | `sn-lifecycle`；泛“项目瘦身/Repo 瘦身”咨询不进入 generic work semantic pool |
| 其它 skill 需要调用 `cx-spark`、`cx-deep`、`cx-adv`、`cc` 等当前 profile | 内部调用 `sn-model`；不是用户业务 owner |
| 同步 Feishu/Lark wiki 源数据包 | `lark-knowledge` |
| 读取/格式化/创建/更新 Feishu 文档、评论与 Markdown 发布 | `lark-docs`；远端写入执行 preview、授权匹配与 target/hash/readback 机器 gate，当前 execution grant 覆盖时不重复询问 |
| 个人日历、会议纪要与会议总结上下文收集 | `lark-meeting`；机器 gate 同 `lark-docs` |
| 飞书消息同步/摘要、业务群提醒、远程助手、listener、审批、授权通知和锁屏 daemon | `lark-im`；机器 gate 同 `lark-docs` |
| Base/Sheets 只读结构导出与样本数据分析 | `lark-data` |
| 日报、周报、周计划、OKR 报告与工作上下文整合（组合各 lark 数据域） | `lark-report-flow`；只做整合不重复基建 |
| A/H 股公开行情、K 线、公告、ETF 报告等市场数据同步；自选股管理；板块/ETF/公告/热点市场简报；个股走势分析与多情景方向推测；公开证据调研、金融 evidence pack 校验与 SQLite/FTS ingest 入库回读；可追溯个股报告与风险审核；每日动态与 A/H 周度开盘观察；A 股模拟交易方案、确认与撮合 | `stock`；模拟交易 proposal/confirm 强分离，未确认前不改账户；分析、报告与审核不自动下单 |
| 其它明确领域任务 | 对应领域 skill |

## 典型反冲突

- “看下当前项目实现了什么功能”不进 health 或 `sn-knowledge`，固定到 `wb-repo context/understand`。
- “为什么失败”不进 repository summary，固定到 `wb-repo diagnose`；只有当前请求包含修复或后续出现明确修复意图时才到 `wb-work repair`。
- 已知文件路径读取不走模糊 KB 检索；不知道事实位置、需要索引召回时才走 `sn-knowledge`。
- `sn-cli-ops` 不修源码；`wb-work` 不删除/恢复运行中的 sn-cli session。
- `sn-model` 不持有 understand/bug/review/commit 等业务 prompt；prompt、授权与证据回读归调用方 owner。
- Router 先判断当前产物：只要 Task Instruction artifact→`wb-instruction`；否则业务对象是 Skill→`sn-create-skill`；其余 discussion/decision/design/planning→`wb-plan`。
- “优化 wb-plan 的 prompt”直接归 `sn-create-skill`；“只把‘优化 wb-plan 的 prompt’整理成任务指令，不修改”归 `wb-instruction`。Instruction 的 `READY` 不授予后续写入、提交或发布权限。
- 一个 objective 只能有一个 primary planning owner 和一个 execution source of truth；handoff 后原 owner停止。

## 外部事实强制升级

涉及最新工具、框架、API、产品、价格、竞品、市场或业界现状且模型记忆无法替代时，必须转 `wb-research` 并给来源。本机 sn-cli session/run/profile/Runtime server 状态属于 `sn-cli-ops`，不属于外部研究。

## 受控落盘与澄清

- 不因为路由发生就创建记录；只有明确产物或实质任务收尾才写正式资产。
- `sn-finalize` 只记录脱敏语义 TaskRecord，不复制 Provider transcript 或敏感原文。
- 低风险歧义采用最佳安全判断继续；只有歧义会改变 project、target、audience/actor、数据边界、权限、不可逆副作用或长期事实时才停止澄清。写入、远端、删除等动作已被当前执行授权域和 contract 明确覆盖时，不因动作类型本身暂停。

## 发布语义路由时的验收

- 确定性层：配置校验、全局短语唯一性和路由单测必须 `100%` 通过，严重误直达为 `0`。
- 语义层：维护带期望 owner 的真实表达评测集；每次路由规则/skill description 变更后目标 top-1 owner accuracy `>=95%`，且写入、Git、session 控制等高风险 owner 不允许误直达。
- 静态契约回归只证明 rules/skill/map 一致，不冒充模型语义准确率；没有运行语义评测时不得宣称已经实测达到 `95%`。

运行 `.bin/agent_python -m apps.agent.skill_routing_evaluate --fixture --json` 可用
`skills/internal/sn-chat/references/` 下的完整用例和固定预测验证路由契约。
当前部署的语义评测使用同一入口的 `--print-prompt` 生成盲测输入。生成输入和评分时都按每条用例
实际可选的 owner 筛选，结果的 `excluded_case_ids` 列出排除项。全退役时没有适用的语义用例。
使用 `--semantic --predictions <file> --request <file> --receipt <file>` 验证本次模型结果。
Host 的 project scope、exact phrase、授权和内部 owner 路由由各自的契约测试覆盖。

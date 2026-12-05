# 司南 Sinan - 仓库级 AI 协作约定

> 本文件只补充 Workbench 仓库事实、owner 和自动化执行边界；用户级默认由 Codex / Claude 的全局规则提供。

## 作用域与优先级

- 司南是 Codex、Claude Code、Pi 和 OpenCode 的通用基座，默认作用域为 global。
- 适用顺序：平台约束 > 用户当轮明确要求 > 当前项目及 workflow/skill contract > 本文件 > 用户级默认。同级内容必须按 owner 去重；无法消解的冲突先查 canonical source，不依赖文件加载顺序猜测覆盖。
- 机器事实优先于说明：当前代码、schema、配置解析、installed binary、命令结果、Git 状态和远端回读优先于 README、历史记录与旧产物。
- 不确定的长期规则先形成候选；只有用户明确执行规则、设计或学习 workflow 时，才按对应 owner contract 写入和验证。

## 自动化执行与授权继承

- `interaction_mode` 先确定本轮是只读、方案还是执行。用户明确要求实现、修复、落地、完成、发布、发送或运行端到端 workflow 时，直接进入其声明范围内的 `execution`；复杂度、多 owner 或存在远端步骤不单独触发人工确认。
- 执行授权按 `objective + project + target + data boundary + audience/actor + declared side effects + risk grant` 记录。owner handoff、manager 调用、model stage、恢复执行和同一 workflow 的收尾步骤继承该授权，但不得扩大任何维度。
- Workbench 连续路由使用 host intake 签名并登记的 `WORKBENCH_ROUTE_V1.execution_grant` 传递 intent `authorization_ref`、project、脱敏 objective、scope binding 与精确 `risk_skills`；协议要求业务模型和 owner 只消费 grant，不得自行签发、修改或用自报 `interaction_mode` 扩权。具体副作用开始前，owner 必须把完整 preview 绑定为一次性的 bound grant，至少结构化记录 workflow、actions、targets、data boundaries、audiences、actors、side effects、content type、preview hash、有效期和 nonce；runtime 逐维匹配并记录 receipt。当前同一 OS 用户下的签名 key、registry 与 Python runtime 属于守约 workflow 的一致性、审计和防重放边界，不是抵御同 UID 恶意代码的权限隔离；需要对抗不可信模型或 prompt injection 时，必须改由独立 host broker / principal 持有签发权。无有效 grant 的通用“继续”不产生写授权。
- 在授权域内，owner 连续完成 evidence、preview、dry-run、机器写门禁、本地或远端写入、有限重试、验证、readback、同步和 finalize。`--allow-write`、`--confirm`、`--confirmed`、etag/hash、idempotency key 与 receipt 是必须执行的机器门禁，不等于再次向用户询问。
- 路由命中、skill 自动加载、模型判断或高置信度本身不产生授权；只有用户执行意图或已授权上游 workflow 的明确委托可以产生授权。
- 仅在以下情况暂停：目标或 project 无法唯一解析；target、audience/actor、数据边界、权限或副作用超出原授权；用户改动发生不可消解冲突；contract 明确要求不可代理的人类决策；OAuth/验证码等必须本人完成；安全门禁或阻断验证失败且无安全恢复路径。
- preview 仍用于目标、身份、内容、风险和 hash 的确定性检查与审计。只要检查通过且当前授权覆盖写入，就直接执行，不等待对同一动作的对话式二次确认。

## 当前事实源

- Skill structure Scope、dependency、taxonomy、visibility、routing eligibility、exact route 与业务 scope 的全仓配置清单为 `configs/skills.yaml`，显式装配各 Skill owner 配置；只有 `apps/agent/conf/skill-routing.yaml` 是 generated compatibility view。业务 Stage contract 归对应 Public/Workbench/Project Skill Source，执行扩展部署策略归各自 skill-local config。
- 安全与授权解释：`rules/core-safety.md`；interaction mode 的 Host 实现：`apps/agent/chat_router.py`。
- Skill 注册、结构 Scope、依赖与数据契约：`configs/skills.yaml` 清单及其 owner 配置；生成索引：`skills/index.json`；Scope/Projection contract：`skills/internal/sn-create-skill/references/workbench-skill-contract.md`。
- Stage 的业务 contract/prompt/schema/reference/validator 归其唯一 Source（`skills/public/`、`skills/internal/` 或现有 `<project>/skills/`）；Stage 只声明 business contract 与 optional execution hints，不声明 executor/provider/model/profile/tool/effort。Host/Workbench 决定执行方式，live extension config、profile 与 installed binary 仍需实时检查。
- 项目登记与 scope：`configs/projects/*.yaml`、`apps.workspace.project_scope`；manager：`apps/workspace/conf/managers.yaml`。
- 根目录与实现落位：`README.md`、`apps/workspace/conf/workspace.yaml` 和 `apps.workspace.cli.validate_root_layout`。
- 配置分层：`configs/README.md` 与 `documents/designs/contracts/workbench-configuration-layering-contract.md`。
- 运行态：`rules/runs-write.md`、`rules/runs-write-mandatory.yaml`；任务收尾：`history/README.md` 与 `skills/internal/sn-finalize/references/closeout-contract.md`。
- 启动摘要：`memory/summary.md`，只作索引；关键结论必须回读其 canonical source。

## Skill 分类与入口

- Public wb-* 使用 basic 基础契约，Source 自包含且不依赖内部模型扩展；内部 sn-* 使用 stage 契约，所有业务入口必须登记 entry_stages 并先解析 owner-local Stage。
- Project 可选择 basic、stage 或 local，不派生第四种治理框架；不因公共创建器或宿主变化自动升级既有 Project。
- 创建治理归 sn-create-skill；用户级通用创建使用宿主原生 creator。执行器为 host、subagent、headless；runner/profile 属部署，不写进 Stage。
- 详细准入、执行、失败与迁移约束归 skills/internal/sn-create-skill/references/workbench-skill-contract.md，不复制成另一套配置。

## 路由与 Skill contract

- 请求选择顺序：单个显式 `$skill` → 完整短语 exact route → active workflow continuation → `sn-chat` 语义兜底。exact route 只做归一化后的整句完全匹配，直达后仍由 owner 做授权、object 与 scope 自检。
- `configs/skills.yaml` 是 Skill control plane 唯一装配清单；各字段由清单指向的 owner 配置唯一持有；`structure.scope/project/dependencies` 决定 Source、依赖边界和 Codex Projection，既有 routing/taxonomy/业务 `scope` 保持原语义。`.agents/skills` 只是 owned symlink Projection，绝不作为 Source；其 lifecycle 只由 `sn-create-skill` 管理。`skills/index.json` 由 `.bin/agent_python -m apps.agent.skill_index` 生成。
- `sn-model` 只负责其它 skill 的内部 model/profile 分发，不竞争业务意图，不持有业务授权；业务 prompt、证据、写入与输出契约归调用 owner。
- workflow/skill 必须声明 owner、scope、输入、产物、外部副作用、幂等/重试、机器门禁、阻断状态和完成信号。只写“需要确认”而未标记不可代理人类决策时，默认表示动作必须匹配当前执行授权域，不表示新增一次对话确认。

## Project scope 与数据 owner

- 所有项目写入先解析 project id：显式 `--project` 优先，其次 manager default、cwd/input path、producer/context 与受控环境配置；无法唯一解析时写命令必须失败。
- `WB_PROJECT` 是单进程 project scope；scheduler 启用集合使用 `WB_SCHEDULE_SCOPE`，多个 id 以英文逗号分隔。
- 目录、knowledge/documents/outputs/runs 的真实落点由 `apps.workspace.project_scope`、`configs/projects/*.yaml` 和 `configs/skills.yaml#skills.<id>.data` 解析；AGENTS 不复制可能漂移的路径表。
- 声明 `data` 的 skill 只能写其 owner、projects 和 data contract 允许的目标；未声明 `data` 的 skill 不因此获得任意写入权。
- manager 管理的领域资产必须走对应入口：knowledge、learning、rules、Git、remote systems 和 lifecycle 各归自己的 owner；历史 `documents/designs/**` 仅由 `wb-repo` 只读检查，实现代码可以由 `wb-work` 修改，但正式数据不得绕过 owner API。
- `history/tasks/` 只保存 `sn-finalize` 脱敏后的 TaskRecord，不复制 Provider transcript、原始图片、代码、diff 或本机 session；本机并发状态和活动事务写入 owner 的 `runs/<scope>/...`，终态按 contract 清理。

## 实现与配置落位

- `apps/<id>/` 是功能域实现 owner：runtime、CLI、契约测试与固定机器数据（`conf/`）都落在 app 内；跨项目平台底座是 `apps/workspace/` 顶层模块（paths、project scope、run journal、write policy 等，`PLATFORM_BASE` 清单制），根级 validator/smoke 治理面在 `apps/workspace/cli/`。项目目录不持有 `.py` 实现，项目专属实现按功能域落对应 app；单 skill 专属 handler 下沉到 `<project>/skills/<skill>/scripts/`。
- Skill 配置按使用范围落位：跨项目/类别放 `configs/`，内部共享放 `configs/sn-*.yaml`，Public Host 共享放 `configs/wb-*.yaml`，同项目共享放 `<project>/confs/`，专属配置默认随 Skill 保存；单 Skill 存在已明确项目扩展需求时可放项目 confs 独立文件。项目身份仍由 `configs/projects/` 登记，既有其它 owner 配置与本机覆盖不因本次迁移改变；secret 只来自受控环境或 `.env`，固定协议/schema 放 owner app 的 `conf/`。
- 仓库唯一执行入口是 `.bin/agent_python`：命令 id 路由 + `-m <module>`，注册表为 `apps/workspace/conf/agent-commands.yaml`，不得登记解释器透传 id 或保留 `.py` 直调形态；`.bin/` 其余条目只放外部命令薄 wrapper，`scripts/` 只放维护脚本。
- app 内实现默认一层模块（`apps/workspace/` 顶层底座与 `apps/<id>/cli/` 治理面子目录除外）；新增根级文件、owner package、app、执行入口或落位语义变化时，先更新 `apps/workspace/conf/workspace.yaml` 与相应 validator。

## 验证与交付

- 修改前读取 `git status --short` 并声明 task-owned 文件；保护所有无关脏改。规则文件通过 `sn-rules`，其它 owner-managed 资产通过各自 manager，普通实现由 `wb-work` 执行。
- 改动后运行 `.bin/agent_python -m apps.agent.validation_selector --repo <repo> run --file <path>...` 选择的最小必要验证，并回读 diff、schema/contract 与必要副作用。
- `scripts/validate.sh --quick` 是仓库级健康门禁，仅用于用户明确要求全仓验收、初始化、CI、发布或 selector 的 `--full-repo`；不得用无关脏工作区的失败冒充本轮回归。
- Git 暂存只包含 task-owned 文件，不使用 `git add --all` 混入无关改动。`wb-git` 默认只负责本地 commit；push、历史改写或远端交付仅在当轮执行授权或专属 workflow 明确包含时由对应 owner 完成。
- 无法验证、回读不一致或完成信号缺失时不得宣称成功；最终说明实际产物、执行过的副作用、验证证据、未完成项和剩余风险。

# 司南 Sinan

司南为 Codex、Claude Code、Pi 和 OpenCode 提供通用 Skill、执行、知识、学习和调度能力。默认作用域为 `global`，其文档、规则和记忆位于仓库根目录，运行记录与产出位于 `runs/global` 和 `outputs/global`。

从本仓库目录启动宿主。Pi 首次运行时需信任本仓，可用 `pi --approve` 对本次启动授权。Codex 和 Pi 读取 `.agents/skills/`，Claude Code 读取 `.claude/skills/`，OpenCode 按 `opencode.json` 读取 Skill 源目录。这些入口通过相对链接共用 `skills/public/` 和 `skills/internal/` 中的源文件。

## 专家工作台

工作台可登记多个专家，每个 Workspace 定义自己的流程、角色、Skill 和业务操作。任务属于一个 Workspace。浏览器和本地客户端通过同一套 Python API 查看草稿、执行任务、查询回执和恢复任务。

从仓库根目录运行 `make start` 后打开[本机专家工作台](http://127.0.0.1:5678)。顶部切换项目，在「对话」选择专家，「流程」启动已发布版本，「任务」查看进度与交付，「资产」搜索与预览项目文件。原 Runtime 会话从对话页的「Runtime 历史会话」进入。接入已有专家、导入历史 Task 和使用 Shell 客户端见[专家接入说明](apps/api/docs/expert-workbench.md)。

## 项目与事实源

当前事实源：

- 路由与安全：`rules/`。
- 项目登记：`configs/projects/<project>.yaml`；project id 与同名目录统一。
- Skill registration、结构 Scope、依赖与标准化数据 Skill 的 owner/读写目录：由 `configs/skills.yaml` 清单装配各 owner 配置；
  它是 taxonomy、visibility、routing eligibility、exact route、业务 scope 与结构 Scope 的人工事实源。
  业务 Stage contract 位于其唯一 Source（`skills/public/`、`skills/internal/` 或 `<project>/skills/`）；只有
  `apps/agent/conf/skill-routing.yaml` 是 generated compatibility view。
- manager 固定入口与默认项目：`apps/workspace/conf/managers.yaml`。
- 规则 manager：`.bin/agent_python sn-rules`；统一读取、校验并通过显式门禁修改根/项目 `rules/`。
- Skill Source：`skills/public/`（Public）、`skills/internal/`（Workbench）和 `<project>/skills/`（Project）；
  `skills/index.json` 是可重建索引，各 Host `skills/` surface 是可重建 symlink Projection。
- Agent Runtime：已安装的 `sn-cli` 与 `~/.sn/configs/*.json`；默认受管源码位于 `~/.sn/source/sn-runtime`。
- 当前设计：跨项目设计位于根 `documents/designs/`，项目专属设计位于 `<project>/documents/designs/`，均按 `pending/` 与 `contracts/` 分类。
- 当前学习候选：`runs/global/wb-learning/candidates/`（`LearningCandidate/v2`，由
  `sn-learning` 管理）；历史 `documents/learning/` 与 `documents/insights/` 只保留迁移兼容语义。
- 过往代码与资产变更通过 Git 追溯；实质任务的脱敏语义结果由 `sn-finalize` 记录在本机 `history/`。

## Project scope

项目解析优先级：

1. 显式 `--project <id>`。
2. 对应 manager 的 `default_project_id`。
3. cwd 或输入路径所属项目。
4. producer/context 与进程 `WB_PROJECT`。
5. 根 `.env` 的 `WB_PROJECT`。

写命令无法解析 project id 时失败；在 `configs/skills.yaml` 声明 `data` 的
skill 还必须满足其 `projects` 范围。`configs/schedule.yaml` 顶层的
`enabled` 与 `enabled_projects` 控制 scheduler 总开关和生效项目集合；
`WB_PROJECT` 只表示单进程上下文。

## 数据落位

| 数据 | 落点 | 规则 |
|---|---|---|
| 项目知识 | `<project>/knowledge/` | 正式写入走 knowledge manager |
| 项目资料 | `<project>/documents/` | 当前领域指南及项目专属 design/research/insight；按需建分类，不复制 knowledge |
| 项目交付物 | `<project>/outputs/` | 根 `outputs/` 只放 repo/global 交付物 |
| 当前学习候选 | `runs/global/wb-learning/candidates/` | `sn-learning` 只生成候选，`sn-training` 冻结、验证、委托 owner 并解析 |
| 当前设计 | 根或 `<project>/documents/designs/{pending,contracts}/` | 跨项目写根，项目专属写项目目录；不保存实现记录、归档或旧版本 |
| Workbench 活动运行态 | `runs/<project|global>/...` | 只保存 Workbench manager 与业务流程状态 |
| Workbench TaskRecord | `history/tasks/` | Git 同步的脱敏语义快照；pending 直接由记录派生，不是 TUI transcript |
| Agent 会话与执行 | `${SN_CLI_HOME:-~/.sn}` 内部 Runtime 数据库 | 由 `sn-cli` 统一管理；UI 只经 BFF 和公开 CLI/HTTP 读取 |
| Skill 写入事务 | `runs/<project|global>/<skill>/active/<run-id>/` | `finish()` 删除事务目录 |
| 长期规则与记忆 | 根或项目 `rules/`、`memory/` | 只保存当前有效事实 |

当前 Runtime 使用 `${SN_CLI_HOME:-~/.sn}/state/runtime.db` 持久化
Session、Run、queue、execution 与 event。该路径只说明 owner，不是 Workbench
集成接口；Workbench 通过 `apps/workspace/sn_cli.py` 调用公开 `sn-cli`。根
`history/` 只保存 Workbench 任务级语义，不改变这一边界。

## Runtime provider

Profile、Session、Run、Tmux、Agent loop 与 Runtime server 由 Go `sn-cli` 管理。
Workbench 的 HTTP API 要求 `sn-cli --json version` 返回 `schema_version=1` 和
`contract_version=9`。可用 `SN_CLI_BIN` 指定兼容的本机可执行文件。四个宿主可以从仓库目录直接加载 Skill。

```bash
sn-cli --json server info
sn-cli --json server doctor
sn-cli --json profile list
sn-cli --json profile show cx-spark
sn-cli --json profile check cx-remote
printf '%s\n' '检查当前 diff' | sn-cli cx-spark --effort xhigh
sn-cli exec cx-deep --cwd "$PWD" < request.md
sn-cli req api-cc < request.md
sn-cli --json session exec cx-deep --task-id agent --cwd "$PWD" < request.md
sn-cli --json session exec cx-deep --queue --task-id agent --cwd "$PWD" < request.md
sn-cli --json session exec cx-deep --queue --session-id <session_id> --task-id agent --cwd "$PWD" < request.md
sn-cli --json agent api-cc --queue < request.md
sn-cli --json run list
sn-cli --json run get --run-id <run_id>
sn-cli --json run result --run-id <run_id>
sn-cli --json run cancel --run-id <run_id>
sn-cli --json tmux start cx --cwd "$PWD"
sn-cli tmux attach --tmux-id <tmux_id>
```

一次性无 Session 调用按 Profile 类型分流：CLI 交互式 direct 使用
`sn-cli <cli-profile-id>`，CLI 非交互任务使用 `sn-cli exec <cli-profile-id>`，API
单次请求使用 `sn-cli req <api-profile-id>`。Session 每个 Turn 显式选择
`session exec|req <profile-id>`；默认同步执行，只有带 `--queue` 才提交 durable
queued Run。`run get/result/events/watch/cancel`
负责观察和控制 durable Run。Tmux 是独立手工交互载体，不是 Session carrier，
也不提供结构化 transcript/result。`profile` 只提供
`list|show|check`，`run` 只提供 durable Run 管理 action，二者都不是执行
入口。API-only Agent Kernel 使用 `agent <api-profile-id>`，`--queue` 表示排队。

`sn-model` 是可选的 generic headless
extension：消费 self-contained `ModelExecutionRequest/v1`，按 portable quality hints 和自己的部署
配置选择 profile。Public Skill 不调用 `sn-cli`，不选择 profile 或 effort；它可以校验 Host 回传的执行元数据。

[`apps/agent/conf/runtime.yaml`](apps/agent/conf/runtime.yaml) 是 Workbench 的
Runtime live capability probe manifest：声明主要入口、需探测的 action 与 Web
profile allowlist。调用方以已安装 CLI 的真实入口和 action 为准；缺失能力
fail closed，不读取 Runtime 私有文件或恢复已删除 namespace。

完整会话与历史契约见 Go Runtime 的 `docs/session-history-contract.md`；Workbench 现行边界见 `documents/designs/contracts/ai-workbench-architecture.md`。

## 架构

```text
User / UI / API / CLI
    -> Task + Context
    -> Router
    -> Runtime
    -> Provider / Tool
    -> Artifacts
```

| 层 | Owner |
|---|---|
| project governance | `apps/workspace/`（顶层底座 + `cli/` 治理面） |
| task / runtime BFF | `apps/workspace/task/`、`apps/workspace/sn_cli.py` |
| agent controls | `apps/agent/` |
| runtime/provider | 外部 Go `sn-cli`、`~/.sn/` |
| scheduler | `apps/schedule/` |
| knowledge | `apps/knowledge/` |
| content | `apps/content/`（内容和媒体工具，显式指定司南项目） |
| API/UI | `apps/api/`、`ui/` |

Task System 依赖方向固定为：

```text
apps/schedule -> apps.workspace.task -> sn-cli
```

## 目录规则

- `apps/<id>/` 是功能域实现 owner：runtime、CLI、契约测试与固定机器数据都落在 app 内；跨项目平台底座是 `apps/workspace/` 顶层模块（通过 `apps.workspace.*` import，`PLATFORM_BASE` 清单制），根级 validator/smoke 在 `apps/workspace/cli/`。项目专属实现按使用方落位于 `<project>/<domain>/`（通过 `<project>.<domain>.*` import，登记到 `apps/workspace/conf/workspace.yaml` 的 `project_code_packages`）与 `<project>/skills/<skill>/scripts/`。
- Skill 全仓/跨项目配置放 `configs/`；内部/Public 共享分别用 `sn-*.yaml` / `wb-*.yaml`，项目共享放 `<project>/confs/`，专属配置默认随 Skill。既有其它 app 配置不随此次迁移改变；app 内 `conf/` 保存固定机器数据。
- 在仓库根目录可直接运行 `.bin/` 下的命令，例如 `.bin/agent_python doctor`。
- `scripts/` 放项目级内部入口与维护脚本。
- Skill Source 按结构 Scope 唯一落位：`skills/public/<skill>`、`skills/internal/<skill>`、
  `<project>/skills/<skill>`。`configs/skills.yaml` 清单装配后的 `skills.*.structure` 声明
  `scope/project/dependencies`，依赖只能由较小 Scope 指向相同或更大 Scope。
- Host Projection 统一使用 owned symlink：Public Host 与 HOME 环境变量的唯一配置是
  `configs/skills.yaml#control_plane.projections.home_envs` 数组，所有创建、更新、检查、清理和 rollback 共用该
  resolver；某个变量不存在或为空就跳过，不推断 Host 默认目录。Workbench → `.agents/skills`，
  Project → `<project>/.agents/skills`。
  `~/.agents/skills` 保留为可显式传入的兼容 surface，但 `make skill` 默认不执行该投影；
  `~/.claude/skills` 也不再作为硬编码 fallback 创建、刷新或清理。Projection 绝不是 Source。
  `sn-create-skill` 通过 `.bin/agent_python skill-governance {create,inspect,validate,doctor,sync,move}`
  统一治理；`make skill` 刷新索引并同步 owned Projection，`make skill check` 只读检查当前状态，
  `make skill clean` 只删除当时由同一配置或显式 `--surface` 激活、且 ownership manifest 与 readback
  一致的 Public 投影。
- 根目录语义与 Python 落位由 `apps/workspace/conf/workspace.yaml` 和 `apps.workspace.cli.validate_root_layout` 校验。
- Secret 只通过环境变量或被忽略的本机配置提供，不进入 Git。
- 配置分类、命名和加载优先级见 `configs/README.md`；Knowledge 配置位于 `configs/knowledge.yaml` 和 `configs/knowledge-models.yaml`；根环境变量目录以 `apps/workspace/conf/environment.yaml` 为事实源，使用 `.bin/agent_python config-doctor --json` 做脱敏体检。

`sn-finalize` 在实质任务收尾时写入随仓库 Git 同步的脱敏 TaskRecord；记录用户文本原指令或图片解析内容、skill 的 `why/what/how`、精细结果摘要、Git 证据引用、非 Git 决策上下文、验证与用户反馈，不写或复制 Runtime session/transcript、原始图片、代码或 diff。pending 直接从 `history/tasks/` 派生，本机并发锁位于 `runs/global/wb-finalize/state/`。

## 发起任务

日常请求只需记住六类表达，由路由选择 entry skill（事实源：
`configs/skills.yaml#control_plane.routing.intent_families`）：

| 意图 | 表达 | 入口 skill |
|---|---|---|
| ask | 问、查、了解 | `sn-chat` |
| design | 讨论、判断、设计、规划 | `wb-plan` |
| work | 做、改、修、验证 | `wb-work` |
| operate | 看运行、停止、恢复 | `sn-cli-ops` |
| deliver | 提交 | `wb-git` |
| learn | 复盘、优化自己 | `sn-learning` |

三种直达方式：单个显式 `$<skill-id>`（或 `/<skill-id>`、`skill: <skill-id>`）；完整命中全局唯一
确定性短语（如「帮我做个执行计划」→ `wb-plan`、「把这段需求整理成任务指令」→ `wb-instruction`）；
未命中短语时由 `sn-chat` 根据已登记 Source 生成的 Workbench Skill catalog 语义兜底分流。路由只选择
owner，不产生执行授权。

```bash
# 探测一条输入会路由到哪个 skill
.bin/agent_python -m apps.agent skills route --text '帮我做个执行计划'
.bin/agent_python -m apps.agent skills route --check
```

公共 skill 中两个常用入口：`wb-plan` 承接非 Skill 任务的讨论、技术判断、设计与规划，
内部按需选择 DISCUSS / DECIDE / DESIGN / PLAN 四档深度，只有 PLAN 要求
self-contained、decision-complete、execution-ready 的 Execution Graph；
`wb-instruction` 把口语化、零散的任务描述整理成另一个 AI Agent 可直接执行的
Task Instruction（Status: READY 只表示语义完整，不构成执行授权）。

## 常用命令

在仓库根目录可直接运行 `.bin/commit`。将这个独立的 Bash 脚本复制到 `PATH` 中的目录后，即可在其他 Git 仓库使用下文的 `commit` 命令。它只依赖 Bash 3.2+、支持
`git add --pathspec-from-file=- --pathspec-file-nul` 的 Git
和已认证、能够执行只读工具的完整 Codex CLI，不依赖本仓库、Python、`sn-cli`、Task/Stage 或配套 prompt 文件。它直接使用
`codex exec`，固定只读沙箱及 `gpt-6-sol + medium`。每次调用使用 `--ignore-user-config`，关闭 plugins、memories、
chronicle 并清空 MCP 配置，只保留必要读取能力。Codex 子进程固定使用 `CODEX_HOME="$HOME/.codex-aip"`，
覆盖外部继承的 `CODEX_HOME`，认证和用户级资产从该目录读取；保留 `--ephemeral`，不修改日常 Codex 配置或父 Shell 环境。
使用标准 OpenAI 服务，不继承用户配置里的自定义 provider。全部提交实现和 prompt 都在这个文件内；复制单文件即可使用，
不要求安装目录有其它文件。运行目录必须位于目标 Git 仓库内；仓库存在 `AGENTS.md` 时会读取适用规则，缺少时也可运行。
进度计时、符号链接检查和临时清单使用系统自带的 `sleep`、`readlink`、`mktemp` 等工具，不需要安装额外工具。
Shell 在本地检查所选 diff 的敏感信息。发送给 Codex 的初始 prompt 只包含任务、范围、文件名与状态等元数据，
不嵌入文件正文、diff 或规则正文；统一启用只读工具，由 Codex 按候选功能组读取必要规则和 diff。
每次工具输出建议不超过约 6000 tokens，大文件按 diff 片段读取，遇到截断缩小范围补读，不能仅凭文件名猜测变化。
每次调用前检查实际 stdin 字节数，遗漏文件或提交说明格式错误后的修正请求也受相同上限约束，不回传旧模型回复正文。
如果完整清单使 prompt 超过 128 KiB，脚本将冻结的完整文件清单、适用规则路径及修正反馈写入本次运行的私有临时目录，
prompt 只传清单路径、文件总数和任务，由 Codex 分段读取。清单保留稳定 ID 和初始暂存标记，不截断或重新编号，
退出时清理；不生成持久配套文件。如果移出清单后任务及附加说明仍超限，则报告实际字节数并在调用模型和 Git 写入前停止。
128 KiB 是脚本的保守输入预算，不是模型 token 上限；Codex 自动加载的规则、运行时指令和后续工具结果另占上下文，
本脚本不能保证整个会话永不超限。没有分词器、Python 或配套 prompt 文件依赖，也不通过截断输入或扩大窗口配置绕过限制。
默认以便于追溯、搜索和回滚为目标，优先按独立功能、问题修复、重构或维护目标分批，结合变更类型、兼容影响、
迁移关系和依赖顺序安排提交。独立事项分别提交，同一功能的源码、测试、配置和文档保持同批；不按目录、扩展名或
固定数量机械拆分，也不把无关事项塞进一个提交。只有一个完整目标或无法安全拆开时允许单批。
每批标题保留具体功能或问题的业务关键词，正文只说明本批必要信息。Shell 在写入前
检查全部分组覆盖、消息格式、既有暂存边界、HEAD/index 与文件基线，再用显式路径暂存、创建 commit 并回读。
`--single` 将选中范围作为一个提交，省去模型拆分决策；可与 `--path` 组合，`--staged` 自动采用单批提示。
单批仍完整读取证据并校验全部文件，不改变模型或推理强度。同批按 tracked/untracked 分组，使用 NUL 路径流
执行至多两次 `git add`；初始已暂存且无工作区变化的路径跳过重复暂存。index 校验使用路径、模式和 blob 哈希，
避免反复生成整个暂存区的二进制 diff；普通文件的内容指纹按有界分块共用 Git 进程，仍逐项比较内容和可执行标记，
符号链接及子模块继续单独检查。实际耗时仍取决于变化规模和模型响应。
模型回复只作为数据解析，不作为 Shell 执行。prompt 直接提供完整清单，或提供分段读取清单的路径及必需 ID 范围；若回复遗漏文件或提交说明格式不合格，
显示遗漏 ID 与路径、出错批次和校验原因（条数错误包含实际条数），并在 Git 写入前要求模型重新生成完整分批。
两类问题共用一次纠正机会，修正请求只附遗漏清单和校验错误；仍未通过则停止，不自动补交、省略文件或放宽格式。
模型调用失败、协议结构错误、越界或重复分组、暂存边界违规、状态漂移及 Git 写入失败不自动重试，部分 commit 和 index 保留。
提交规则内嵌在脚本中，可通过 `commit --print-prompt` 审核。默认处理当前 worktree 的全部非忽略变化，
按功能分批生成中文 Conventional Commits；所有初始 staged 文件进入第一批，不编辑源码、不运行 hooks、
不 push 或改写历史。`--dry-run` 和 `--print-prompt` 只在本地输出实际将发送的有界 prompt，不含文件或规则正文，
不调用模型；超大清单的临时路径在预览命令退出后同样清理。`--print-command` 输出启用只读 Shell 工具的命令。按需读取的内容仍会进入模型上下文；
分批与说明以实际 Git 证据为准，缺少依据时不猜测。
正常执行隐藏 Codex 与 Git 的详细输出，每 5 秒提示当前阶段；完成后只显示提交 hash、主题和结果。
失败显示错误及是否已进入 Git 写入；Codex 的详细 stderr 不输出。审核选项仍保留完整输出。

```bash
commit --print-prompt             # 只输出完整 prompt，不调用模型
commit --dry-run                  # 只输出命令和 prompt
commit                           # 按功能分批提交全部当前变化
commit --single                  # 全部选中变化只生成一个提交
commit --single --path src --path tests # 限定范围并一次提交
commit --staged                   # 仅提交初始 staged 内容，作为单批
commit --path src --path tests    # 只处理仓库根下的 literal 路径
commit "重点说明兼容性修复"        # 补充提交说明；不能扩大权限
```

首次初始化使用：

```bash
make init
```

该命令通过 Homebrew 安装 Python 3.13、Node 和 Go，通过 `.bin/agent_python doctor --fix` 准备 Python 环境，安装 UI 依赖并执行 quick validation。默认通过官方安装器将已验证的 Runtime v9 提交安装到 `~/.sn/source/sn-runtime`。可用 `SN_RUNTIME_DIR=/path/to/runtime make init` 指定本地源码，或用 `SN_RUNTIME_REF=<ref> make init` 指定兼容版本。安装后会检查机器协议和命令接口。

`sn-cli` 安装会更新二进制并只补充 `~/.sn/configs/` 中缺失的配置，不覆盖或删除已有 profile。需要 tmux 会话或音视频能力时执行 `make init-features`；provider 凭证、登录态和大型模型不属于初始化强依赖。

```bash
make help
make init
make start
make status
make logs
make stop

.bin/agent_python -m apps.workspace.cli.validate_root_layout
.bin/agent_python -m apps.workspace.project_scope doctor --json
.bin/agent_python -m apps.workspace.fact_owner doctor --json
.bin/agent_python -m apps.workspace.write_policy doctor --json
.bin/agent_python -m apps.workspace.run_journal doctor --json

# 局部改动：显式给出本轮文件，按 machine contract 选择验证。
.bin/agent_python -m apps.agent.validation_selector \
  --repo . run --file .bin/commit --file skills/public/wb-git/prompts/commit.md --json

# 仓库健康验收：只在需要时显式运行。
bash scripts/validate.sh --quick
```

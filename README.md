# 司南 Sinan

司南为 Codex、Claude Code、Pi 和 OpenCode 提供通用 Skill、执行、知识、学习和调度能力。默认作用域为 `global`，其文档、规则和记忆位于仓库根目录，运行记录与产出位于 `runs/global` 和 `outputs/global`。

可在本仓库目录启动 Codex、Claude Code、Pi 或 OpenCode，直接用自然语言交代任务。仓库自带的 19 个 Skill 已退出日常会话。源码、配置和脚本仍可在 `skills/public/` 与 `skills/internal/` 查阅。

## 专家工作台

工作台可登记多个专家，每个 Workspace 定义自己的流程、角色、Skill 和业务操作。任务属于一个 Workspace。浏览器和本地客户端通过同一套 Python API 查看草稿、执行任务、查询回执和恢复任务。

从仓库根目录运行 `make start` 后打开[本机专家工作台](http://127.0.0.1:5678)。顶部切换项目，在「对话」选择专家，「流程」启动已发布版本，「任务」查看进度与交付，「资产」搜索与预览项目文件。原 Runtime 会话从对话页的「Runtime 历史会话」进入。接入已有专家、导入历史 Task 和使用 Shell 客户端见[专家接入说明](apps/api/docs/expert-workbench.md)。

## 项目与事实源

当前事实源：

- 交互模式、授权与安全：`rules/`。
- 项目登记：`configs/projects/<project>.yaml`；project id 与同名目录统一。
- Skill registration、结构 Scope、依赖与标准化数据 Skill 的 owner/读写目录：由 `configs/skills.yaml` 清单装配各 owner 配置；
  它是 taxonomy、visibility、业务 scope 与结构 Scope 的人工事实源，不再包含路由表。
  业务 Stage contract 位于其唯一 Source（`skills/public/`、`skills/internal/` 或 `<project>/skills/`）。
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

`sn-finalize` 在后台工作流显式调用时写入随仓库 Git 同步的脱敏 TaskRecord；记录用户文本原指令或图片解析内容、skill 的 `why/what/how`、精细结果摘要、Git 证据引用、非 Git 决策上下文、验证与用户反馈，不写或复制 Runtime session/transcript、原始图片、代码或 diff。pending 直接从 `history/tasks/` 派生，本机并发锁位于 `runs/global/wb-finalize/state/`。

## 发起任务

直接描述目标即可，例如「看下当前项目实现了什么功能」或「帮我做个执行计划」。当前 Workbench 把这类请求交给宿主。即使上次对话点名了已退役的 Skill，「继续」也不会重新加载它。

`configs/wb-projections.yaml` 的 `retired_skills` 是退役清单。源码和注册仍供后台命令、定时任务及历史查询使用。要恢复某个 Skill，从清单移除该名称后运行 `make skill`，即可恢复仓库内的入口。若还需要用户级入口，用 `.bin/agent_python skill-governance sync --surface <host>=<绝对目录>` 指定要发布的宿主。已有项目和第三方 Skill 仍按各自配置使用。

```bash
# 查看这句话的实际路由；当前返回 decision=host
.bin/agent_python -m apps.agent skills route --text '帮我做个执行计划'
# 检查已发布的路由、目录和宿主链接
make skill check
```

## 常用命令

`commit` 命令由 sn-cli 仓库的 `bin/commit` 维护，随 sn-cli 的 `make install` 安装到 `PATH`；用法与边界见 sn-cli 的 `docs/commit.md`。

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
  --repo . run --file skills/public/wb-git/prompts/commit.md --json

# 仓库健康验收：只在需要时显式运行。
bash scripts/validate.sh --quick
```

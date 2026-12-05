---
design_id: runtime-current
design_type: architecture
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-20
---

# Runtime 当前架构设计

## 结论

当前 Runtime 已在 `/Users/yang/go/run/runtime` 按公开 contract 完成，不保留旧版
compatibility reader、shim 或双栈。一个 `sn-cli` 按 Profile 类型和执行语义提供
互斥的公开执行面：

- `sn-cli <cli-profile-id>`：CLI direct 交互调用，不记录；
- `sn-cli exec <cli-profile-id>`：CLI 非交互单次执行，不记录；
- `sn-cli req <api-profile-id>`：API 单次请求，不记录；
- `sn-cli session exec|req <profile-id>`：维护 Runtime 本地 Session/Turn/history，
  默认同步，`--queue` 表示 durable queued；
- `sn-cli tmux ...`：CLI Profile 的独立手工交互 window；
- `sn-cli agent <api-profile-id>`：唯一 API-only Agent Kernel，`--queue` 可选。

`sn-cli run ...` 是 durable Run 控制面，不提供 `submit`。
`sn-cli profile ...` 仅保留 `list|show|check`，不再执行 Profile。Profile ID
紧跟 `exec|req|agent` 或 `session exec|req` 的语义 namespace；旧形式不是
兼容入口。

公开管理面固定使用 `server` namespace，不保留 `system` alias。管理 action
默认输出紧凑 human 文本；leading global `--json` 选择当前 machine-contract
输出；API Profile、Agent 和 Run watch 的 stream 统一为严格 NDJSON。

Runtime 与 Workbench 保持 owner 分离：Workbench 拥有业务 Task/Session、skill、
memory、Stage 和 fallback；Runtime 只拥有本地执行 Session、Agent loop 和 durable
Run。调用方通过公开 CLI/HTTP 和显式 correlation ID 集成，不直接读取 `~/.sn`。

## 实现架构

```text
<cli-profile> ───────────────> Command Bridge direct ─> target CLI
exec <cli-profile> ──────────> Command Bridge exec ──> target CLI
req <api-profile> ────────────> Model Core ────────> API Driver

session exec|req <profile> ─> Session Service ─┬─ req ───────────> Model Core
                                               └─ exec ──────────> Command Bridge

tmux ... ───────> Tmux Service ─────> Command Bridge interactive mode
agent <api-profile> ───> Agent Kernel ─────> Model Core + configured ToolExecutor
run ... ───────> Run Harness ───────> SQLite WAL + queue + checkpoint
```

| Owner | 源码 | 职责 |
| --- | --- | --- |
| Profile facade | `profile/` | 解析统一配置并分流到 Command/Model catalog |
| Command Bridge | `command/` | argv/env、typed adapter、process replacement |
| Model Core | `model/`、`contract/` | 一次 model call、typed event/error/result |
| API Driver | `provider/openai`、`provider/anthropic` | HTTP/SSE wire codec，一个 attempt |
| Session Service | `session/` | 文件型会话、上下文投影、external tool result |
| Tmux Service | `tmux/` | 交互 window、send/attach/interrupt/stop |
| Agent Kernel | `agent/` | 唯一 model/tool loop、预算、pause/resume/cancel |
| Run Harness | `run/` | durable identity、queue、journal、reconciliation |
| Store | `store/sqlite/` | WAL 与 terminal publish barrier |
| Transport | `internal/cli`、`transport/http` | decode、调用 application service、encode |
| Composition root | `internal/runtimebootstrap/` | 依赖装配 |

## 配置与运行目录

source：

```text
configs/*.json
configs/runtime/runtime.json
resources/schema/*.json
```

active `${SN_CLI_HOME:-~/.sn}`：

```text
bin/{sn-cli,sn-server}
configs/
runtime.json
resources/
state/runtime.db
tmp/
```

`configs/*.json` 使用 `type=cli|api` 的统一 discriminated schema，分流后仍由
Command/Model 独立领域执行。CLI target 参数全部是普通 argv token；Codex/Claude
adapter 只处理公开 typed `model/effort/cwd/prompt` 与已登记 grammar。direct/exec
模式由公开 namespace 决定，不写入 Profile schema。API
secret 只从 `auth.from_env` 获取。

顶层 CLI Profile direct 调用在 adapter 校验后 process replacement，并继承
目标进程原生 stdio、signal 和 exit code。`exec` 使用同一 CLI Profile loader 与
typed parser，但固定非交互执行语义。

## 关键不变量

- `<cli-profile-id>`、`exec <cli-profile-id>` 和 `req <api-profile-id>` 都不创建
  Session 或 Run，也不处理 tool loop；
- Session 对 API Profile 使用结构化 history，对 CLI Profile 使用 canonical text projection；
- Session `exec` 固定 CLI 非交互执行，Session `req` 固定 API 请求；
  Tmux 固定 CLI 交互模式，Profile 不存在 `exec` 默认值；
- Session 遇到 tool call 只进入 `requires_action`；
- `agent` 拒绝 CLI profile，Profile ID 作为位置参数；
- Agent Kernel 不读 config/profile、不打开数据库；
- Driver 不执行 tool、fallback、retry 或持久化；
- tool 执行前保存 prepared checkpoint；已 started、结果未知时进入
  `needs_reconciliation`；
- result/error、terminal event、terminal state、`run.settled` 和
  `settled_sequence` 同 transaction 提交；
- `run.settled` 后禁止追加事件；
- durable watcher 断开不取消 Run；
- 单个任务失败不终止 worker；
- 默认 tool 只读，写文件和执行命令需在 `runtime.json` 显式启用；
- 无 `type` 的旧 Profile、`runtime.yaml`、旧 namespace、旧 SDK/Run artifact
  不读取。
- global `--json` 只消费 argv 第一项，不截获目标 CLI 参数；Runtime 拥有输出的
  action 才进入 machine renderer，交互式 `tmux attach` 不支持 JSON；
- stream 成功必须以唯一 final record 结束，失败不得输出 final，stderr 只写
  单行 machine-contract error；
- `server info|start` 只报告 `configured_address`，`server status` 不把调用
  进程配置冒充运行实例实际监听地址。

## 已完成实现

- Profile/Command：统一 `configs/*.json` 配置面、严格 `type=cli|api` 分流、
  环境展开、typed adapter、TTY process replacement；
- Model：canonical contract、OpenAI-compatible/Anthropic-compatible JSON/SSE
  driver、typed usage/error、secret redaction；
- Session：Session/Turn/Message/Event/Execution、API/CLI projection、context
  manifest、tool-result 幂等与 retention；
- Tmux：独立 interactive window、paste/send、attach、interrupt、stop；
- Agent：唯一顺序 tool loop、预算、typed pause/resume/cancel、tool effect
  reconciliation、可选 Session 投影；
- Run：SQLite WAL、queue/worker、checkpoint/model_call/tool_effect journal、
  terminal barrier、watch/cancel/retry/reconcile/GC；
- Transport：固定 `exec|req|profile|session|tmux|agent|run|server` CLI namespace、默认
  human/leading global JSON、严格 NDJSON、HTTP/JSON/SSE、`Last-Event-ID`；
- 交付：同一 archive 包含 `sn-cli`、`sn-server`、command/model/runtime config 和
  schema；install/self-update/release 使用相同布局；
- Make：有限任务统一 stage/state/result/elapsed，失败完整回放，`V=1` 输出安全
  转义的实际 argv；`dev` 支持 Darwin/Linux 并在子进程异常退出时 fail fast；
- 清理：旧 `internal/agentrun`、旧 Provider/LLM/daemon/capability/MCP、旧 SDK、
  旧配置和冲突契约已物理删除。

Runtime 仓库内的权威实现契约为：

- `README.md`
- `docs/runtime-vnext-contract.md`
- `docs/cli-routing-contract.md`
- `docs/configuration.md`
- `docs/session-history-contract.md`
- `docs/integration-arch.md`

## 验证证据

新命名契约实施后必须通过：

- `make fmt-check`
- `make test-serial`
- `make test-race`
- `go vet ./...`
- `make make-step-contract-test`
- `make release-check SN_CLI_VERSION=v0.0.0-output`
- `git diff --check`

release gate 覆盖四平台交叉构建、checksum、临时 `SN_CLI_HOME` 默认/覆盖安装、
Profile 校验、human/JSON/NDJSON 输出、CLI direct/exec、API req、
`session exec|req --queue`、`agent <api-profile>`、Run 纯控制面，以及
`sn-server` start/status/stop 与并发生命周期；不写 active `~/.sn`，不执行
Git commit/push。

## 外部集成边界

采用 `wb-subagent` 的 Workbench Model Stage 由 owner 产生闭合 `SubagentRequest/v1`，manager
根据当前原生工具识别 Codex/Claude，并从集中 registry 返回每 Stage 的 fresh-subagent model/effort
launch plan；manager 缺失时直接 inherited native spawn。该路径不读取默认
`skills-execution.yaml`，也不探测或调用 `sn-cli`。其它 Model Stage 仍先按 caller 分流；headless
已登记 Stage 才按 Profile 类型调用 `sn-cli exec <cli-profile-id>` 或
`sn-cli req <api-profile-id>`；session transport 由业务 owner 调用
`sn-cli --json session exec|req <profile-id> --queue` 并管理 correlation、artifact chain 与 receipt。
`wb-design.review` 在交互式路径必须使用全新 `independent_reviewer` subagent，缺少能力时 fail
closed；headless 才通过 `wb-model` 调用 `sn-cli exec cc`，无 fallback 或失败恢复，并由领域
controller 验证 live Claude profile，再通过隔离 HOME、`dontAsk` 只读 settings 与 macOS
`sandbox-exec` 禁止仓库写入。这些 Model Stage 不创建 Runtime Session/Run。
Workbench 不通过 `profile` namespace 执行任务；除领域 controller 通过 `profile show` 做
执行前只读安全门禁外，它只通过公开 CLI/HTTP 集成，不
直接读取 Runtime Profile；必要管理调用已使用 leading global `--json` 与
`server`。Workbench 根据已安装 CLI 实际入口/action 做 capability probe，缺失时
fail closed；Runtime 不伪造已删除的 `features/scheduler`，也不为其它旧调用方
恢复兼容层。飞书自然语言使用专用 `cx-remote` 的
`session exec --queue`，飞书
`$ shell` 保持 Workbench 本地进程执行。

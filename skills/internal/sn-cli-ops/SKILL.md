---
name: sn-cli-ops
description: "Inspect and operate local sn-cli Profiles, managed Sessions, native-TUI Sessions backed by tmux, durable Runs, and Runtime server state. Uses only the public CLI and never edits Runtime storage directly."
metadata:
  short-description: "运维已安装的 sn-cli：Profile、Run、Tmux 与 Server"
  category: workbench
---

# sn-cli-ops Skill

## 内部契约与 Stage 入口

本 Skill 仅面向 sn-workbench，不作为用户级 Public Skill 发布。仓库分类、注册与投影契约由 `sn-create-skill` owner 管理；本包只携带自身业务契约。
业务最小执行单元见 [stages.yaml](stages.yaml)；入口与触发绑定由 configs/skills.yaml#skills.sn-cli-ops.entry_stages 登记。
Host 执行业务前必须解析对应 Stage，再遵守本 Skill 的授权、输入、输出和 readback 门禁；
确定性 Stage 不调用模型，模型执行方式不写进 Stage。

## 概览

`sn-cli-ops` 是 Workbench 内部的本机 `sn-cli` 运行态运维 Skill。它定位 Profile、sn-cli Session、durable Run、
native-TUI 的 tmux 载体和 Runtime server，读取状态与结果，并在已有授权覆盖时执行取消、继续、
重试、关闭或删除。

`sn-cli` 是可选外部 CLI，不是本 Skill 的隐藏依赖：只做概念说明时不需要安装；实际运维前先探测
`command -v sn-cli`。不可用时返回 `unavailable` 和所需能力，不猜测存储路径，也不改用文件直读。
本 Skill 不因为用户说「会话」或单独的 `session` 而被选中；必须出现 `sn-cli` 对象、`$sn-cli-ops`
或 Workbench Runtime 服务对象。

## 对象边界

- **Profile**：CLI/API 执行配置；本 Skill 只做 `list|show|check` 静态检查。
- **Managed Session**：由 `sn-cli session exec|call` 创建，拥有规范化 Turn/Execution 事实。
- **Native-TUI Session**：由 `sn-cli session open` 创建，底层使用私有 tmux PTY；公共控制仍只使用 Session ID。
- **Run**：durable 执行记录；当前公共管理 namespace 是 `job`，对象标识仍是 `run_id`。
- **Server**：HTTP server 与 durable scheduler/worker 生命周期。

普通聊天、浏览器/数据库会话、仓库实现诊断、代码修复、业务任务分发和模型选择不属于本 Skill。
`sn-cli exec` / `sn-cli req` 的模型分发归 `sn-model`。本 Skill 可以观察由其它入口创建的 Run，但不替业务 owner 发起任务。

## 能力探测

```bash
command -v sn-cli
sn-cli --version
sn-cli --help
sn-cli help session
sn-cli help job
sn-cli help profile
sn-cli help server
```

安装版本的 `--help` 是命令语法事实源。不要把旧文档中的 namespace 自动重试到真实运行态；先确认
当前帮助，再执行状态变更。

## 工作流

`resolve object and authorization → inspect → decide → apply if authorized → read back → report`

本 Skill 是 Agent 执行的运维 Stage，不强制为所有 Runtime 子命令再造一套 CLI。外部路由绑定
`inspect|operate|delete`；执行前用 `.bin/agent_python -m apps.agent.stage_entry sn-cli-ops <operation>`
解析对应 Stage，然后执行下面的公开 Runtime 命令。Headless 调度不会自动进入 TUI/attach。

### 1. Profile 与 Server

```bash
sn-cli --json profile list
sn-cli --json profile show <profile_id>
sn-cli --json profile check <profile_id>

sn-cli --json server info
sn-cli --json server status
sn-cli --json server start
sn-cli --json server stop
```

`profile check` 是静态检查，不会调用 Provider，也不证明环境变量、网络或远端服务可用。Server 状态变更
后用 `server status` 回读。

### 2. Managed Session

```bash
# prompt 通过 stdin 或命令支持的 input 参数提供
sn-cli --json session exec <cli_profile> [--session-id <session_id>] [--cwd <cwd>]
sn-cli --json session call <api_profile> [--session-id <session_id>]

sn-cli --json session list [--state <state>] [--interface managed]
sn-cli --json session show --session-id <session_id>
sn-cli --json session messages --session-id <session_id>
sn-cli --json session events --session-id <session_id>
sn-cli --json session executions --session-id <session_id>
sn-cli --json session execution --session-id <session_id> --execution-id <execution_id>
```

使用 `--queue` 时会创建 durable Run；随后通过 `job` namespace 观察。是否启动新的业务任务由调用方
业务授权决定，单纯查看普通对话不包含发起新 Turn。

### 3. Native-TUI 与 Tmux

```bash
sn-cli session open <cli_profile> --detach [--cwd <cwd>]
sn-cli session list --interface native_tui
sn-cli --json session show --session-id <session_id>
sn-cli session attach --session-id <session_id>
sn-cli --json session send --session-id <session_id> "<text>"
sn-cli --json session interrupt --session-id <session_id>
sn-cli --json session close --session-id <session_id>
```

tmux 只是私有载体，没有公共 `tmux` namespace 或 `tmux_id`。`send` 的 accepted 只表示传输被 tmux
接受，不等于 Provider 完成；native-TUI 不产生规范化 transcript、Turn 或 Message。关闭后以
`session show` 和对应 Run 状态回读。

### 4. Durable Run

```bash
sn-cli --json job list
sn-cli --json job get --run-id <run_id>
sn-cli --json job result --run-id <run_id>
sn-cli --json job trace --run-id <run_id>
sn-cli --json job events --run-id <run_id>
sn-cli --json job watch --run-id <run_id>

sn-cli --json job cancel --run-id <run_id>
sn-cli --json job continue --run-id <run_id>
sn-cli --json job retry --run-id <run_id>
sn-cli --json job reconcile --run-id <run_id>
```

`job` 只控制已有 Run，不提交新工作。native-TUI Run 在这里是只读对象，停止窗口必须使用
`session close`。取消、继续、重试或 reconcile 后用 `job get` 以及需要时 `job result/events` 回读。

### 5. 删除

```bash
sn-cli --json session delete --session-id <session_id>
```

删除必须由当前明确授权覆盖，并在执行前固定精确 Session ID。公开 CLI 不承诺 trash/restore，不能把
删除描述为可恢复操作；执行后用 `session show` 或 `session list` 确认结果。

## 安全边界

- 只使用安装版本公开的 `sn-cli` 命令；不直接编辑或删除 Runtime home 内文件。
- `start|stop|cancel|continue|retry|reconcile|interrupt|close|delete|gc` 都是状态变更，必须落在当前授权范围。
- 不输出 secret、Provider 环境、完整敏感 prompt 或不必要的 transcript。
- 不把 accepted、queued、进程存在或 Tmux pane 内容当作业务完成；使用对象 owner 的终态与结果回读。
- 不自动升级 Runtime，不改 Profile，不清理全局数据，除非用户单独明确这些目标。

## 输出契约

最终输出包含：

- CLI 是否可用及实际版本；
- 对象类型与精确 ID；
- 执行前状态、实际命令类别和执行后回读；
- 是否发生状态变更；
- 当前能力边界、未完成项和剩余风险。

只读请求不产生状态变更。操作失败时保留原错误，区分命令不可用、对象不存在、状态不允许和业务尚未终态。

## 验证

```bash
python3 -m unittest discover -s tests -p 'test_*.py'
```

真实运维的完成信号来自相同公开 CLI 的 `show|get|result|status|list` 回读，而不是本地文件推断。

## 完成标准

- 唯一定位 Profile、sn-cli Session、Run 或 Server；
- 每个状态变更都有当前授权与精确目标；
- 通过公共 CLI 回读最终状态；
- 明确 native-TUI、tmux transport 与 durable Run 的不同证据边界。

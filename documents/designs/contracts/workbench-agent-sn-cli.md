---
design_id: workbench-agent-sn-cli
design_type: feature
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-12
---

# Workbench Agent 对话界面与 sn-cli 契约

## 结论

Web 工作台提供一个对话优先的 Workbench 助手。Workbench 负责 project scope、
业务 Agent 路由、Skill、产品状态和 UI；`sn-cli` 负责 Profile、Session、Turn、
Execution、durable Run 与 Provider 调用。

Workbench 只认 installed `sn-cli` 暴露的当前执行契约：CLI direct、
`exec`、`req`、`session exec|req`、`agent` 和 Tmux，Profile namespace 仅作
`list|show|check` 管理面，Run namespace 仅作 durable Run 控制面。Web 任务使用
Session 与 Run；Tmux 是独立的人工交互入口，不创建 Runtime Session，
也不进入 Web 任务调用链。

## 目标与边界

- 支持首屏加载、新建对话、连续追问、状态轮询、停止、删除和产物查看。
- UI 展示 Workbench Agent、当前业务 owner、可用 Skill、默认执行 Profile、模型
  和可验证的 usage；缺失数据明确降级。
- Workbench 不复制 Provider adapter、Session 存储或 Agent tool loop。
- Workbench 不读取或写入 `~/.sn`，只调用 `sn-cli` 公开接口。
- API/UI 不返回 Profile env、auth、endpoint、完整 argv、command、binary 路径、
  Runtime 本机路径、原始错误文档或协议/build 版本。
- 当前实现只面向 installed `sn-cli` 的公开接口，不提供旧字段、alias、shim、
  fallback 或双栈。

## 当前执行契约

### 机器调用

- 所有管理调用把 `--json` 放在 argv 第一项。
- 唯一全局硬条件是 `sn-cli` binary 可执行。根帮助或等价 usage 只用于软探测
  Workbench 需要的 Profile 管理、Session、Run 和 Tmux 执行面；某个执行面缺失时将对应产品功能标为
  warning/不可用，不阻断其它执行面，也不精确比较 contract、build、namespace
  或 capability 清单。
- `apps/agent/conf/runtime.yaml` 只记录一级执行面、可软探测的二级 action 和 Web
  Profile allowlist。二级 action 未暴露时只产生 warning，并从本次可用操作中
  自动剔除，不把整个 Runtime 判为不可用。
- `server info/doctor/status/start` 等二级 action 只在探测可用时调用；缺失时禁用
  对应服务检查或自动启动能力。
- 真实执行 argv 固定为：

```text
sn-cli <profile-id> [profile-options...] [input]
sn-cli exec <cli-profile-id> [profile-options...] [input]
sn-cli req <api-profile-id> [profile-options...] [input]
sn-cli --json session exec <cli-profile-id> [runtime-options...] [input]
sn-cli --json session req <api-profile-id> [runtime-options...] [input]
sn-cli --json agent <api-profile-id> [--queue] [agent-options...] [input]
sn-cli --json tmux start <profile-id> [tmux-options...] [input]
```

- 顶层 `sn-cli <cli-profile-id>` 只保留 CLI direct 语义；Workbench 闭合任务
  按 Profile 类型显式使用 `exec` 或 `req`。对话 Web 与需要多阶段
  artifact 传递的业务 owner 使用 `session exec|req`，需要 durable queued
  时加 `--queue`。Profile ID 紧跟语义 namespace；不存在 `profile <id>`
  执行、`session run|submit`、`agent run` 或 `run submit` 兼容入口。
- durable queued execution 前仅在 `server status/start` 均可用时执行幂等的
  `server status → server start → server status`。

### Profile

`web_profile_allowlist` 定义 Web Profile 候选。若对应二级 action 可用，则继续
使用以下证据判断其是否可选择：

1. ID 位于 `web_profile_allowlist`；
2. `profile list` 与 `profile show` 的 `kind` 一致且为 `cli` 或 `api`；
3. `profile check <id>` 成功并包含该 ID。

`profile list/show/check` 缺失或失败只影响增强信息：记录 warning，并回退到
Workbench 人维护的 allowlist，让真实 Profile/Session 调用完成最终确认；不会
升级为 sn-cli 全局不兼容。

Session 对 CLI Profile 使用 `session exec` managed subprocess，API Profile 使用
`session req` API executor。执行模式由 namespace 决定，Profile 不再持有 `exec`，
也不依赖 `prompt_delivery`、`transport` 或 Tmux。
二者都是执行方式，不是业务 Agent。

当前产品 Profile DTO 只有：

```text
id, kind, label, ready, ready_for_web, model?, driver?
```

### Session 与 Run

- 创建和续轮按 Profile 类型调用
  `sn-cli --json session exec <cli-profile-id> [options...]` 或
  `sn-cli --json session req <api-profile-id> [options...]`，用户输入通过 stdin。
  默认同步执行；Web 后台任务加 `--queue` 提交 durable queued Run。
- CLI Profile 提交 `--task-id`、`--cwd`、`--retention` 和可选
  `--session-id`；model/effort 等 Provider 执行配置继续由 Runtime Profile
  snapshot 管理，Workbench 不复制或覆盖。CLI Profile 可透传 Web 用户偏好的
  model/effort。
- API Profile 提交 `--task-id`、`--retention` 和可选 `--session-id`，不得传
  `--cwd`。
- UI 为首次提交生成稳定的 `session_<32hex>` 与 `client_request_id`，用于 queued
  Run 尚未物化 Session 时的关联和网络重试幂等；Runtime 校验并采用该 Session
  ID，Run ID 仍由 Runtime 生成。
- Session 读取组合 `session show/messages/events/executions`；Run 读取组合
  `run list/get/events/result`。
- `session show` 和 `run get/cancel` 的 machine wrapper 只在 adapter 内解包。
- Execution 的 `spawn_intent|running|settled` 映射为产品处理中或对应
  `completed|failed|cancelled` outcome。
- 当 Execution 已有明确 terminal outcome、对应 Run 仍为
  `needs_reconciliation` 时，adapter 幂等调用 `run reconcile --run-id` 收敛
  durable Run，不重放 Provider。
- 停止只调用 `run cancel --run-id`；删除只调用
  `session delete --session-id`。Runtime 返回的 `moved_to` 不透传 UI，只映射为
  `recoverable=true` 状态；当前 Web 产品不提供 restore 入口。
- queued Run 尚未 materialize Session 时，详情、状态和停止直接从 Run 构造产品
  视图；取消后没有 Session 文件可移动时，删除按幂等成功返回
  `recoverable=false`。
- `request.task_id` 是 Workbench project correlation，BFF 将其映射为
  `project_id` 并按项目隔离列表与续轮。

### wb-design 混合 Stage

- `wb-design.clarify`、`wb-design.design`、`wb-design.plan` 与
  `wb-design.align` 在交互式线程返回闭合 `host_task`，优先由每阶段全新 subagent 完成；能力在
  启动前不可用时才允许当前 host agent 直接完成同一 task。
- 交互式 `wb-design.review` 必须由全新 `independent_reviewer` subagent 完成，不读取默认
  `skills-execution.yaml`、不调用 `sn-cli`，也不允许主线程自审。headless review 仍通过
  `wb-model --stage wb-design.review` 调用 `sn-cli exec cc`，不创建 Session/Run，也不配置 fallback
  或 failure recovery。
- headless controller 在 subprocess 前调用 live `profile show cc` 验证 Claude CLI；执行时用隔离 HOME、
  `dontAsk` 只读 settings 和 macOS `sandbox-exec` 在 OS 层拒绝仓库写入，否则 fail closed。
- 后续 Stage 输入包含此前 canonical artifact 引用和 digest；活动 run 只保存结构化 artifact
  与完成执行摘要，不复制 Provider transcript、组装 prompt、stdout/stderr 或 Session receipt。
- design 原位维护同一 pending；review `revise` 最多触发三轮修改，第三轮记为
  `review_exhausted` 并保留 findings，继续需独立记录 `proceed_with_findings`。review 调用失败不消费 round、不跳过审查，也不改投其它 profile。

## Workbench 产品契约

### 配置

- 产品只有一个“默认执行器”，新对话和后台入口统一使用该 Profile。
- 可调配置通过 `/api/config/runtime` 读写，公开配置只有 `chat_profile`。
- 本机选择保存在 `runs/global/api/state/current/config.json`；该文件不复制
  `~/.sn` Profile 内容。
- `/api/config/runtime` 只返回：

```text
config, effective, session_runtime_owner, profiles, service, validation
```

- 不返回 transition alias、不可选 Profile 清单或协议版本数据。

### Agent 与会话 DTO

- 顶层 Agent 固定为 `workbench`，`mode=automatic`。
- `active_owner` 来自最新 user message 的脱敏 route envelope；无证据时显示
  “自动分配”，不猜测。
- `capabilities` 只包含 active project 当前加载面中 enabled、source 存在且可路由
  的 Skill。
- Session DTO 提供会话标识、项目、产品状态、Profile、消息数、usage 和
  active/latest Run。
- Message DTO 提供 role、content、sequence、Turn/Run/Profile correlation、
  tool call、error 标记和脱敏 routing。
- Session、Message 与 Run 统一使用 `profile_id` 和 `run_id`，不提供
  `runtime_profile`、`provider_profile` 或 `provider_run_id` 过渡 alias。
- route envelope 随 Runtime Session input 保存，BFF 读取时从用户正文剥离；
  `client_request_id` 用于网络重试幂等。
- usage 只采用 Runtime 的真实 usage；CLI 未提供 token usage 时返回
  `available=false`，仍展示轮次和耗时。

### UI

- 左侧为项目与会话列表，中间为对话、任务状态、产物和固定输入框。
- Agent、当前任务、文件、设置与系统状态通过按需抽屉展示。
- 设置页只显示 allowlisted Profile 的人类标签、CLI/API 类型、模型、driver 和
  折叠后的 Profile ID。
- 页面与公开 API 不显示 machine contract、Runtime build 或 Tmux 配置。
- 活动任务提高轮询频率，空闲会话降低频率；发送使用稳定
  `client_request_id`，网络失败可安全重试。

## 健康与降级

- 只有 binary 不可执行时 Runtime 整体标为 `unavailable`。Profile、Session、
  Tmux 任一一级执行面无法探测时整体标为 `degraded`，仅关闭对应产品功能；
  不因版本字段、精确 namespace/capability 或任一二级 action 缺失而全局阻断。
- 产品健康拆分为“一级执行面”“任务服务”“Profile 就绪”和“可选 Tmux”；
  二级 action 缺失只显示 warning，并从对应操作入口自动剔除。
- Tmux 二级 action、独立 Provider 环境变量和裸模型后端不属于 Web 任务健康
  门禁。
- `/api/state` 的项目外壳可独立加载；sessions、runtime runs、执行配置、Skill
  和 Agent 信息分别降级并写入 `degraded_sections`。
- 公开错误只保留可操作的产品文案，路径、凭据和 machine error document 必须
  脱敏。

## 验收契约

- adapter 测试覆盖 binary 与一级执行面软探测、二级 action 自动剔除、Profile
  判定、按 `type=cli|api` 分流的真实 argv、stderr typed error、Session/Run wrapper、Execution、
  停止和删除。
- API 测试覆盖当前配置 DTO、协议数据脱敏、项目隔离、幂等提交、Agent DTO 与
  健康降级。
- UI 必须通过 TypeScript 检查和 production build。
- live smoke 对已探测到的二级 action 覆盖 `server info/doctor/status`、
  `GET /api/state`、新建、续轮、状态轮询、停止和删除；若 Runtime 返回
  `recoverable` 只校验该状态映射，不承诺 Web restore。缺失 action 记 warning
  并跳过，整个 Web 任务调用记录不得出现 `tmux` namespace。

---
design_id: runtime-cli-server-namespace
design_type: interface
scope: repo
project_id: 
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-04
---

# Runtime CLI server namespace 与输出契约

## 结论

Runtime 公开 CLI 直接将固定 namespace `system` 改为 `server`，不保留 alias、
shim 或兼容 reader。管理面默认输出面向人的紧凑文本；只有放在 namespace 前的
全局 `--json` 才选择稳定 JSON。`agent --stream`、`run watch` 与 API
`req --stream` 继续输出严格 NDJSON；CLI Profile direct 保持目标
进程原生 stdin/stdout/stderr 与 exit code。

Make 默认只显示阶段、结果、耗时和关键路径，`V=1` 才显示实际命令。
实现只增加显式轻量 renderer 和阶段 helper，不引入第三方 CLI UI、颜色、
spinner、遥测或配置开关。

## 目标与非目标

- 目标：
  - 公开命令只保留 `sn-cli server info|doctor|start|status|stop|update`；
  - 让终端直接使用管理命令时简洁可读，让 Workbench 等调用方通过
    `sn-cli --json ...` 获得纯净且稳定的机器结果；
  - 保持 stream/watch 为一行一个 JSON document 的 NDJSON；
  - 保持 CLI Profile/shortcut 的透明进程桥接语义；
  - 统一 Make 的阶段输出、失败诊断、耗时与详细命令开关；
  - 同步必要的 Workbench 调用方、Runtime 文档、测试和 release smoke。
- 非目标：
  - 恢复任何旧 namespace、旧 Profile、旧 artifact reader 或 compatibility
    shim；
  - 重做 Profile、Session、Agent、Run、Provider 或 Store 领域架构；
  - 为 Workbench 伪造已经不存在的旧 `features` 或 `scheduler` 能力；
  - 修复 Workbench 全部历史 Runtime 兼容问题；
  - 引入通用反射 pretty-printer、第三方 CLI UI、颜色、spinner、遥测或新的
    用户配置；
  - 安装 active `~/.sn`，或执行 Git commit、push、release、publish。

## 已实现事实

- Runtime 的固定 namespace 已硬切为
  `exec|req|profile|session|tmux|agent|run|server|help|version`；不提供 `system` alias 或
  shim。`system` 只可能像其它自由 ID 一样由用户显式配置为普通 CLI/TTY
  shortcut，不具有 server 语义。
- 管理 action 默认输出紧凑 human 文本；leading global `--json` 使用
  `schema_version=1`、`contract_version=3` 的稳定 machine contract。
- 顶层隐式 Profile 只接受 CLI direct；它与 `exec <cli-profile-id>` 使用
  同一 CLI Profile loader 和 typed parser，但 direct 在 adapter 校验后 process
  replacement，stdio、signal 和 exit code 保持原生。`profile` 仅作管理面。
- `req --stream`、`agent --stream` 与 `run watch` 均使用严格 NDJSON；
  三条真实调用链已覆盖成功唯一 final/末行，以及 event 后失败无 final。
- Session query 在 machine mode 返回业务结果；交互式 `tmux attach` 明确拒绝
  machine mode。
- Workbench 必要管理调用已迁移为 leading global `--json` 和 `server`，并根据
  已安装 CLI 的真实入口/action 做 capability probe；Runtime 不伪造旧
  `features/scheduler`。
- Runtime 既有安装配置保护、PID identity、lease/lifecycle lock 与并发 smoke
  已保留；macOS 进程 identity 瞬态读取失败会短暂重试，但仍 fail closed。
- Make 默认 server 地址统一为 `127.0.0.1:8080`；有限任务统一阶段输出，
  `V=1` 显示安全转义后的真实 argv；Make 变量和 `dev` 子进程生命周期均有
  contract test。

## 设计

- owner 与职责：
  - `internal/cli` 只负责全局输出模式解析、调用既有 application service、显式
    human/JSON/NDJSON encode，不建立第二套状态机；
  - `server` namespace 复用并保留当前安全的 PID identity、lease 和 lifecycle
    lock；改名不改变 server 生命周期语义；
  - 各 action 继续拥有自己的业务结果结构；输出层只选择编码形式，不重塑领域
    对象；
  - Make 只负责任务入口和统一阶段提示，release/install/provider 脚本继续拥有
    各自业务检查；
  - Workbench 只迁移必要公开调用，不直接读取 `${SN_CLI_HOME:-~/.sn}`。
- 核心流程：
  1. `sn-cli` 只在 argv 前缀消费零个或一个全局 `--json`，随后解析固定
     namespace；`sn-cli cx --json` 中的 `--json` 必须原样传给目标 CLI。
     shortcut 只映射 CLI/TTY Profile，并直接透传所有 native args。
  2. Runtime 拥有输出的管理 action 返回业务值，由显式 renderer 在默认 human
     与 global JSON 之间选择；JSON stdout 只包含一个结果 document。TTY CLI
     Profile 保持目标进程原生输出，`tmux attach` 不支持 JSON。
  3. 普通错误写入 stderr，格式为简洁文本；global JSON 错误写入 stderr 的单个
     compact JSON document，stdout 为空且 exit code 非零。
  4. API `req` 非 stream 默认只输出 assistant text；如果只有 tool call 或没有
    文本，输出包含 state/finish reason 的可诊断摘要；global JSON 输出完整
     result。CLI Profile/shortcut 不进入该流程。
  5. `agent --stream`、`run watch` 和 API `req --stream` 的 event 与 final
     record 均使用 compact encoder，保证每个非空行都可独立 `json.Unmarshal`。
     成功时恰有一个 final record，且它是 stdout 最后一行；失败时不输出 final，
     已产生的完整 NDJSON 行可保留，stderr 只输出一个 compact machine-contract error
     JSON，exit code 非零。
  6. Make 默认通过统一 helper 输出 `state=started`；终态使用
     `state=completed result=success` 或 `state=failed result=failure`，并包含
     elapsed 和关键产物。失败时完整回放底层 stdout/stderr。`V=1` 显示实际
     argv，并传播给嵌套 `make -C`；`run/dev` 采用实时输出，不缓存长期进程日志。
- 数据或配置边界：
  - 全局 `--json` 是公开 CLI transport 选择，不进入 Profile argv、Session
    history、Run request 或配置文件；
  - JSON 成功结果保留各 action 现有业务字段，不增加无价值的统一 `data`
    envelope；
  - `server doctor/info` 声明 `schema_version=1`、
    `contract_version=3`、真实 `namespaces` 与 `capabilities`，但不得声明旧
    `scheduler` 或不存在的 durability feature；Workbench 以实时 capability
    probe 判断当前可用入口和 action；
  - stream/watch 不受 global human renderer 影响，固定为 NDJSON；
  - stream/watch 以“存在唯一 final record”作为成功终止标志；缺失 final 且
    exit code 非零表示失败，不能用 human 错误或第二条 stream error 混淆；
  - Make 只使用 `V=1` 这一调试开关；默认 server 地址统一为
    `127.0.0.1:8080`；
  - `server info|start` 只报告 `configured_address`；`server status` 不把当前
    调用进程配置冒充运行实例实际监听地址。
- 关键取舍：
  - 采用 leading global `--json`，避免扫描 argv 后误吞目标 CLI 的原生参数；
  - 不保留 `system` alias，让错误及时暴露，避免永久双栈和文档漂移；
  - 采用 action-aware 显式 renderer，不使用反射式通用格式化，换取稳定文案和
    可诊断性；
  - 不制造旧 Workbench capability 的兼容假象；必要调用方只迁移 namespace 和
    JSON 选择，历史 compatibility 差异作为独立后续问题；
  - Make helper 只统一横切输出，不承载 build/test/release 业务逻辑。

## 实现结果与验证

- 已完成：
  1. 在 Runtime 增加输出上下文、human/JSON/NDJSON renderer 和根参数测试；
  2. 将 `system_vnext.go`/测试重命名为 `server_vnext.go`/测试，同步根路由、
     server composition、self-update 自检、帮助、文档和 release smoke；
  3. 迁移 Profile/Session/Agent/Run 管理输出，修复 stream/watch final record；
  4. 完善 Make target 分组、阶段输出、失败回放、耗时、关键路径、`V=1` 和默认
     server 地址；
  5. 将 Workbench JSON 调用统一为 leading global `--json`，迁移必要
     `system→server` 调用和 `wb-session` 文案，并重新生成 skill index；
  6. 运行双仓最小验证、Runtime race/vet/release gate，最后回读 diff 并
     reconcile 当前设计契约。
- task-owned 文件：
  - Runtime：`internal/cli/root.go`、`internal/cli/output*.go`、
    `internal/cli/{profile,session,agent,run}_vnext*.go`、
    `internal/cli/server_vnext*.go`、`cmd/sn-server/main.go`、
    `internal/cli/update/update.go`、`Makefile`、必要的 `scripts/*.sh`、
    `runtimetest/commandgolden/**`、`README.md`、`docs/*.md`；
  - Workbench：`wb/task/sn_cli.py` 的独立调用 hunk、对应测试、
    `scripts/bootstrap.sh`、`scripts/validate.sh`、`workbench/wb-session/**`、
    `wb/lark/workflow_daily_report.py`、对应日报测试、生成的
    `skills/index.json`；
  - 设计：本 pending 与实现后 reconcile 的
    `documents/designs/contracts/runtime-current.md`。
- 验证：
  - 2026-07-28，以下 Runtime 与 Workbench 门禁均已实际通过；
  - Runtime targeted：`go test ./internal/cli ./internal/cli/update
    ./runtimetest/commandgolden`、`bash -n scripts/*.sh install.sh`；
  - Runtime gate：`make fmt-check`、`make test-serial`、`make test-race`、
    `go vet ./...`、`make release-check SN_CLI_VERSION=<valid-semver>`、
    `git diff --check`；
  - CLI smoke：help 只含 `server`、`system` 失败、human 输出无 JSON 包装、
    global JSON 可解析、stream/watch 每行可解析、shortcut/native argv 与 exit
    code 不变；stream 失败在首个 event 前和 event 后都必须无 final、stderr
    只有一个 compact error JSON；
  - Make smoke：`make help`、默认输出不泄漏 recipe、`make V=1
    sn-cli-build` 显示实际 argv、`make make-step-contract-test` 验证变量安全和
    `dev` 生命周期、`make run` 默认地址正确；
  - Workbench：validation selector 选择的最小验证，以及
    `bash -n scripts/bootstrap.sh scripts/validate.sh`、sn-cli client/runtime
    compatibility/日报路径单测、skill index check 和 skill lint。
- 停止条件：
  - 实现要求恢复旧 namespace、伪造旧 capability 或改写既有 P0 安全语义；
  - 必须覆盖无法安全共存的用户未提交改动；
  - 需要安装 active `~/.sn`、远端写入、发布或 Git 写入；
  - 新证据表明 CLI Profile/shortcut 无法保持原生 stdio/exit code，或 JSON
    stdout 无法保持纯净；
  - 出现会改变公开命令、JSON 字段或 Make 使用方式的新用户可见分叉。

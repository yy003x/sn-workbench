# Runtime v9 集成

Workbench 是本机 BFF，Runtime 是唯一 Session/Run owner。CLI machine envelope 只接受
`schema_version=1, contract_version=9`；HTTP 使用独立的 v9 DTO，不读取数据库、Session 文件或 tmux carrier。

## 连接与授权边界

`SN_CLI_BIN` 选择公开 CLI。能力检查只读 version、machine help、server info/status；二进制能力
不代表监听端点能力。提交前还检查 loopback HTTP `/readyz` 和 v9 关联查询。
不会自动安装、激活、启动或恢复 Runtime。HTTP 禁用代理环境与 redirect；token 只在服务端使用。
Web Profile allowlist 不因本集成扩大。未知能力、未就绪或旧 contract 会阻止提交。

## 身份、查询与控制

- `run_id` 标识一次 durable Run；`session_id` 标识 managed Session；两者不互相补位。
- `request.task_id` 是调用方项目关联，当前映射为已登记 project ID，不是唯一业务任务 ID。
- `client_request_id` 用于同 Session 的请求重查；相同 ID 更改内容或 project 是 409。
- `labels.workbench_workspace_cwd` 是 BFF 解析后的工作区关联；API Profile 不接收 cwd 参数。
- `GET /api/runtime/runs` 使用 `project,workspace_cwd,limit,state,kind,session_id,profile_id,before_run_id`。
  project 与工作区不匹配为 400；不接受 raw task_id 绕过 project 解析。
- 响应 `{runs,next_cursor}`。项目在 Runtime 服务端筛选；游标保持服务端时间/ID 排序。
  游标失效为 404，应清除游标并刷新首页。纯 Runtime 工作区最多扫描 1000 条，允许空中间页带游标。
- detail/events/stop/send 必须通过 scope 检查；跨项目为 404。取消 accepted 不等于终态，需继续回读。
  native_tui 不提供 managed 控制；paused/requires_action/reconciliation 不自动恢复。

## SSE 与错误

Session `/api/chat/sessions/{session_id}/watch` 保持长期订阅；Run
`/api/runtime/runs/{run_id}/events` 以 Accept 选择 JSON/SSE。只投影安全事件字段，不代理原始 data/request/error。
SSE id/sequence 是十进制 uint64 字符串。显式 `after_seq=0` 优先；省略时才消费单个 Last-Event-ID。
重复、空、负值、溢出游标失败；心跳无 id。Run settled 后刷新事实并关闭 Run 订阅，Session 不因此结束。
下游断开会取消上游读取，但不会取消 Run。断流不是完成信号，浏览器不能自动重试 POST。

产品错误形态：`{"detail":{"code":"...","message":"...","retryable":false}}`。
参数 400/422，缺失/跨 scope 404，冲突 409，未就绪/不兼容 503，上游错误 502，超时 504。
retryable 只用于解释，不授权重放 mutation。读取失败不冒充空集合；可选状态区块降级必须显式标记。

## 本地开发与离线类型

```bash
.bin/agent_python api-openapi
.bin/agent_python -m unittest discover -s apps/api/tests -p 'test_*.py'
.bin/agent_python -m apps.workspace.cli.validate_entry_surface
.bin/agent_python -m apps.workspace.cli.validate_root_layout
```

OpenAPI 从当前 `apps.api.main:app` 源码导出，不访问 8765 或任何运行中 API。
`product_models.py` 是 Web DTO owner，`schemas.py` 是请求 owner。HTTPX 显式声明在仓内 requirements；
只使用仓内开发环境，不通过导出命令安装依赖、启动服务或写入 API state。


## 前端与隔离验收

`ui/src/App.tsx` 只装配会话、任务和设置页面；`workbenchState.ts` 保存轻量请求／事件逻辑。
UI API 客户端为 `ui/src/api.ts`，数据类型只从 `ui/src/api.generated.ts` 引用，不维护另一份 DTO。
作用域切换中止旧请求，版本检查拒绝迟到结果；临时 SSE 错误保留浏览器原生重连。
只读请求恢复入口为 `GET /api/chat/sessions/{session_id}/requests/{request_id}`；
查找失败或预算耗尽不会自动重新提交。

```bash
.bin/agent_python web gen:api
.bin/agent_python web typecheck
.bin/agent_python web test
.bin/agent_python web build

# 指向任务临时目录中从当前 Runtime v9 源码构建的 sn-cli；相邻目录必须有 sn-server。
SN_CLI_BIN=/absolute/test/bin/sn-cli .bin/agent_python -m unittest apps.api.tests.test_runtime_v9_integration
SN_CLI_BIN=/absolute/test/bin/sn-cli .bin/agent_python api-fixture --serve
```

集成夹具只使用临时 SN_CLI_HOME、API state、三项目 registry／产物和随机 loopback 端口。
Provider 为本机 HTTPS 固定响应；CLI 为忽略业务内容的临时受控命令。
`api-fixture --serve` 提供已构建 UI、22 条真实 CLI 分页夹具，并输出测试 URL；默认选择受控 CLI。
结束进程时回收它自己的服务与夹具，绝不启动、安装、激活或停止用户现有 Runtime。

TLS 限制：Runtime v9 只接受 HTTPS Provider。当前夹具的临时 CA 在 Linux 可由测试进程的
SSL_CERT_FILE 提供；**该 Linux 分支尚未在本次 macOS 环境验证**。macOS Go 使用系统钥匙串，
不读取 SSL_CERT_FILE，因此默认未受信任的自签夹具会失败于 `x509: certificate signed by unknown authority`。
不要关闭 TLS 验证、自动导入系统信任，或把该失败转为验收通过；需另行提供受信任测试环境。
在用户已明确授权本机测试信任与回滚时，可通过 `SN_WB_FIXTURE_TLS_DIR=/absolute/private/directory`
复用其中的 `fixture-ca.pem`、`fixture-key.pem`。目录仅当前用户可访问，私钥权限为 0600；夹具不会修改、
删除外部证书材料或自动管理钥匙串。信任操作由本轮执行者单独完成，限制到 loopback SSL／测试二进制，
记录证书指纹，结束后移除该证书的信任与新增 keychain 条目并回读；不得扩大成管理员域或常驻信任。
CLI 的 completed／failed／cancelled、真实 BFF 创建／去重／跨 Turn scope 与 SSE 可独立验证。

浏览器验收仍是独立门禁，必须实际操作工作区／Profile、发送、分页、结果／产物、取消、刷新、
断线续读、快速项目切换和异常状态。构建成功、静态 HTML 返回 200 或 TestClient 通过均不能替代它。
没有浏览器工具或 API 成功证据时，不满足计划的完整端到端完成条件。

项目资产按 registry 的 documents／knowledge／outputs owner 路径读取。项目产物为
`outputs/<project>/`，非 `<project>/outputs/`；overlay=none 不注入项目 Skills 或知识。
列表不会创建目录，跨项目、路径逃逸、敏感路径与越界符号链接不能通过预览入口。

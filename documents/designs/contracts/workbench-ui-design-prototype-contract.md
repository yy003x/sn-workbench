---
design_id: workbench-ui-design-prototype-contract
design_type: contract
scope: repo
project_id:
design_state: done
phase_mode: single
owner: wb-design
manager: wb-design
last_updated: 2026-08-03
---

# Workbench UI 契约

UI 是当前项目、任务、能力、知识、规则、说明和系统状态的入口，不承载 owner 业务规则。

## 页面

| 区域 | 当前能力 |
|---|---|
| Project selector | 显式切换请求使用的 project id |
| Chat | 创建和切换 session、发送消息、批量或单条删除、选择 runtime profile、查看 operator 状态并停止活动任务 |
| 任务 | 展示 scheduler task、当前 runtime run 与任务进度 |
| Agent 视图抽屉 | 查看 agent 状态与活动上下文 |
| 能力 | 展示 `skills/index.json` 的 skill inventory |
| 知识 | 搜索项目 knowledge、预览当前 outputs |
| 规则 | 查看当前规则 |
| 说明 | 查看当前 UI/prototype 文档 |
| 系统 | 健康检查、runtime profile 配置与校验、测试 run 与日志 |

## Runtime

- UI 使用 Runtime 返回的已验证 profile，不拼 provider 命令。
- 创建 run 时任意 command 与 `provider_env` 直传被 BFF 拒绝。
- Profile choices、validate 与命令预览由 `sn-cli` 校验；错误直接显示给用户。
- API/CLI/tmux 是执行 transport，不作为额外的模型配置层。
- Runtime Run 与 Session 由 `sn-cli` 统一管理；UI 展示活动执行和持久化会话视图。

## 数据边界

Project 切换不改变服务 cwd。Chat Session facts 持久化在
`~/.sn/sessions/`，Run 权威状态与结构化结果保存在
`~/.sn/state/runtime.db`，并由 Session 通过 `run_id` 关联；UI 只经 API/BFF
读取，不直接访问 `~/.sn` 或自行维护消息文件。

# 输入路由规则

每轮交互模式先于任务类型：先判断 interaction mode 和执行授权域，再判断任务类型。事实不清先读 canonical source；只有缺失答案会实质改变 scope、target、audience/actor、数据边界、副作用或验收时才澄清。

## 宿主承接

每轮对话都由宿主直接处理，Workbench 不再把输入路由到 Skill：没有完整短语直达、语义分流、active owner 续接或意图族映射。Skill 源码、后台命令和历史记录按原样保留，历史消息中的 owner 字段只用于展示，不会重新激活。

Workbench API 在提交 turn 前由 `apps/agent/chat_router.py` 生成宿主信封：只携带 `interaction_mode` 与可选的 execution grant，作为 provider 上下文传入；History/API 展示仍还原用户原文。信封不选择 owner，也不产生新授权。

## 授权模式

| mode | 触发 | 允许 | 禁止 |
|---|---|---|---|
| `review-only` | review、审查、看是否合理 | 读文件、看 diff、列风险 | 写文件、提交 |
| `discovery-only` | 查现状、确认实现、盘点 | 读本地事实、列未知项 | 修改文件、直接决策 |
| `proposal-only` | 方案、架构、规则、memory、数据边界讨论 | 给选项、影响范围、拟改文件；明确要求时写 pending/draft | 创建最终产物、自动实现 |
| `execution` | 执行、修改、实现、落地、完成、发布、发送、运行 workflow | 在执行授权域内写入、调用、owner handoff、验证、回读和收尾 | 超出授权域、绕过 contract 门禁、混入无关改动 |

`rules/`、`memory/`、`knowledge/`、project scope、fact owner 和长期 Agent 行为默认 `proposal-only`；用户明确要求执行相应规则、设计、学习或数据 workflow 后进入 `execution`，不再逐文件二次确认。后续只说“继续”只有在有效 execution grant 可回读且 project/scope/risk 未变化时才延续既有授权域；它不产生新授权。

## 优先级

1. interaction mode 与执行授权域先于任务类型。
2. 本地事实和外部事实分开；外部可变事实需要查证来源。
3. 诊断与修复分开说明；当前请求已含修复时连续执行，不重复询问。
4. 项目写入先解析 project id；无法解析必须失败。
5. 复合任务在同一 objective 内连续完成，不要求用户逐个选择入口。

## 实现归属

- 平台与功能域 Python 实现统一放 `apps/<id>/`；跨 app 平台底座是 `apps/workspace/` 顶层模块（`PLATFORM_BASE` 清单制），根级 validator/smoke 治理面在 `apps/workspace/cli/`。项目专属实现放 `<project>/<domain>/`（登记到 `apps/workspace/conf/workspace.yaml` 的 `project_code_packages`）或 `<project>/skills/<skill>/scripts/`。
- 根 `scripts/` 只放项目级 shell / 无扩展入口；共享 Python 命令放 `apps/<id>/` 内并经命令 id 暴露。
- 通用 Agent Runtime、Provider、Session、History 与 Runtime memory 归外部 Go `sn-cli`；Workbench 的业务 skill 通过 `sn-model` 统一分发模型 profile，通过 `sn-cli-ops` 操作运行态。
- Workbench 只保留 `apps/workspace/sn_cli.py` BFF、业务编排和独立的任务级语义 TaskRecord；TaskRecord 不读取或复制 Runtime 数据。
- 运行产物不得写入源资产目录。

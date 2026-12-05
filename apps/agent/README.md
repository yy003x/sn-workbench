# Agent Control

`apps/agent` 是 Agent 控制面 app，承接 context、skill、learning 和 tool metadata 可见面与 Python 实现。

边界：

- `apps/agent/tool_registry.py` 只管理工具目录、schema、metadata、可见面和 doctor。
- 工具真实调用、危险 capability 校验和外部命令执行归外部 Go `sn-cli`。
- `skills/` 保存 skill 源资产，`memory/` 只保存当前长期事实。
- `sn-finalize` 通过 `.bin/agent_python sn-finalize` 与 `apps/agent/finalize.py` 写入 Git 同步的脱敏任务语义快照，并管理下一轮用户反馈；不调用或修改 `sn-cli`。

稳定入口：

```bash
.bin/agent_python agent --help
.bin/agent_python agent context project-summary --question "看下当前项目实现了什么" --json
.bin/agent_python agent skills doctor lint
.bin/agent_python -m apps.agent skills route --text "看下当前项目实现了什么功能"
.bin/agent_python -m apps.agent skills route --check
.bin/agent_python agent tools doctor --json
.bin/agent_python sn-learning --help
.bin/agent_python sn-finalize --help
.bin/agent_python sn-rules --help
.bin/agent_python -m apps.agent --help
```

`configs/skills.yaml` 是 Workbench exact route 与宿主 envelope 的人工事实源；生成的
`apps/agent/conf/skill-routing.yaml` 与 `apps.agent.skill_router` 提供无模型的完整短语 exact route。
未完整命中且没有 active continuation 时回到可移植 `sn-chat`，由其自己的 YAML 用户级 Skill
catalog 完成语义分流；Workbench 只在外层叠加 project scope、授权与审计。

`.bin/agent_python sn-learning` 是 `sn-learning` manager entrypoint。学习候选写入 `runs/global/wb-learning/candidates/`，默认项目为 `global`。`.bin/agent_python sn-finalize` 把 canonical TaskRecord 写入 Git 跟踪的 `history/tasks/`，pending 直接从 TaskRecord 派生，本机并发锁写入 `runs/global/wb-finalize/state/`。`.bin/agent_python sn-rules` 统一读取、校验和显式修改根级与项目级 `rules/`；写命令要求 scope、写入门禁和确认词。

新增实现放入 `apps/agent/*.py`；跨 app 调用只走 `.bin/agent_python <command-id>`。

# Agent 机器配置

这里保存 Agent 消费的机器协议和固定数据，不是日常配置入口：

- `runtime.yaml`：Workbench 与 `sn-cli` 的兼容能力契约。
- `validation-selection.yaml`：显式 task-owned 文件到固定 validation check id 的选择契约。
- `schemas/`：结构化协议 schema；`skills-control-plane.schema.json` 描述唯一 Skill control
  plane 的合法枚举和结构，跨字段不变量由 `apps.agent.skill_control_plane` 执行。
- `catalog.json`、`tools/`：固定目录和工具 metadata。

`runtime.yaml` 的当前 clean-cut probe 面包含 `exec|req|profile|session|tmux`；
Session 执行 action 是 `exec|req`，是否 durable queued 由调用时的 `--queue`
决定。`skill-runtime.yaml#model_execution.recovery.headless` 只指定 CLI
Profile，执行固定走 `sn-cli exec`，不再配置 `exec` 布尔字段。

Skill taxonomy、加载面与 scope 的人工配置是 `configs/skills.yaml`；本目录不保存由它生成的路由视图。
业务 Stage 归 owner-local `stages.yaml`；optional extension 的 profile/model/effort 映射归 extension
自己的 config，不得成为 Public Skill correctness dependency。

非 API CLI Agent prompt 不维护第二份 Stage catalog；审计结合 owner-local Stage 与 self-contained
request 调用点：

```bash
.bin/agent_python -m apps.agent.agent_task audit --json
```

历史 `documents/designs/**` 保留原 metadata，由 `wb-repo` 只读 list/read/inspect/doctor；它们不再
对应 live Skill、controller、Stage 或全局 policy。

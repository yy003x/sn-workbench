# Public Skill Source

本目录只保存 `structure.scope=public` 的权威 Skill Source。每个子目录必须是完整、可复制、可验证、
可使用的发布单元；Workbench adapter 只从
`configs/skills.yaml#control_plane.projections.home_envs` 读取 Public Host HOME 环境变量数组，并投影到
已设置变量对应的 `skills/`。变量不存在或为空就跳过，不使用 `~/.agents/skills`、
`~/.claude/skills` 等固定 fallback。

`~/.agents/skills` 的兼容能力仍可通过 `--surface agents=<absolute-skills-directory>` 显式启用，
但 `make skill` 默认不执行它。任一未被环境变量或 `--surface` 激活的旧目录都不会被创建、刷新、
采用或清理。

当前通用 `wb-*` Skill 均以 Public release unit 维护。创建、移动、校验和投影统一走：

```bash
.bin/agent_python skill-governance <create|move|validate|inspect|sync|doctor>
```

公共 Skill 使用基础语义契约：职责边界、输入、输出、授权与副作用、完成与失败。正文不强制固定
章节或 Stage；不依赖内部创建工具。Workbench 内的创建准入和本地打包由内部 owner 管理，
它不对外开放，也不调用真实 Skill Hub 发布 API。

任一 Host `skills/` 目录都只是 owned symlink Projection，不是 Source。Public Skill 不得依赖
`skills/internal/`、任何 Project 或本仓私有 runtime；可选 Workbench 适配信息只放
`configs/skills.yaml#skills.<id>.bindings.workbench`。

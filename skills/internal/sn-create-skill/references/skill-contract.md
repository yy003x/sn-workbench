# Portable Skill Contract

本文是 Public basic 契约的语义说明，不是第四种 contract_mode。Workbench 分类与内部强制 Stage
要求以 [三类 Skill 契约](workbench-skill-contract.md) 为准；Compatible/Portable/Verified 是验证等级，不是执行契约。

## 入口与发现

- 根目录必须存在 `SKILL.md`。
- YAML frontmatter 必须包含与目录一致的 `name` 和清晰的 `description`；其它标准字段与 Host 扩展
  可以存在，但核心行为不得依赖它们。
- description 表达做什么和何时使用；只有真实存在路由冲突时才要求写不适用边界。
- Markdown 正文自由，不要求固定标题或空章节。

## 业务边界

- prompt-only Skill 可以只提供清楚指令；正负触发、相邻 owner 与显式调用行为只在需要时补充。
- 输入缺失策略与稳定输出只在任务依赖特定输入或存在机器消费者时要求。
- 写入、远端调用、发布、提交、删除等副作用逐项列出，不因路由命中自动授权。

## 执行边界

- Public basic Skill 可以不带 Stage；内部 sn-* 的所有业务入口必须绑定 Stage，包括确定性操作。
- 确定性解析、规范化、schema 校验和 readback 优先使用本地脚本。
- 模型 Stage 的 prompt、输入摘要、结果 schema、失败状态和完成信号归业务 Skill。
- executor/profile 只选择如何执行，不拥有业务授权或完成语义。

## 便携性

- 所有包内相对路径从 `SKILL.md` 或脚本自身位置解析并留在 Skill 根内。
- 不隐藏依赖固定 cwd、固定用户名、私有仓库模块、未声明环境变量或某个宿主专属 session；
  Host-specific Skill 可以发布，但必须声明 compatibility。
- 可选 adapter 必须显式探测；缺失时核心 contract 仍可读、可验证、可由宿主原生能力执行。
- Source 不包含 token、cookie、secret、运行日志或模型 transcript；Portable 等级还应去除固定用户
  绝对路径，或把它改写为显式参数/环境约定。

## 可运维性

- 有复杂失败面时区分 invalid input、blocked dependency、execution failed、validation failed 和
  partial side effect；简单内容 Skill 不要求状态机。
- 可重试步骤说明幂等 identity；不可确定的外部写入先 readback，不盲目重放。
- 机器产物或副作用需要最小 receipt；普通自然语言回答不要求 receipt。
- 测试范围由 scripts、schema、风险和所需 Verified evidence 决定。

# Workspace 机器配置

这里保存 Workspace 消费的固定机器数据，不是日常运行配置：

- `environment.yaml`：根 `.env.example` 的字段目录。
- `workspace.yaml`：root layout、workspace bucket、路径 lint 和 Lark 路径规则。
- `managers.yaml`：manager 入口、实现归属、默认项目和回读命令。
- `lifecycle.yaml`：repo 级自我清理的固定 scope、source/action adapter、
  安全排除、精确 legacy owner alias 和 manifest/quarantine/restore/delete
  协议；legacy alias 只接受明确目录名到已登记 manager 的映射，不提供 fallback。
- `lifecycle.schema.json`：人读 `configs/lifecycle.yaml` 的严格
  enabled/cooldown schema。

这些文件进入 Git，没有 `configs/local` 覆盖层。skill 的 owner、适用项目和数据读写目录属于人读配置，唯一来源是 `configs/skills.yaml`；不得在 app conf 重建 owner 路径树。需要日常调整或产生机器差异的字段应迁到 `configs/<owner>.yaml`；Secret 只写 `.env`。

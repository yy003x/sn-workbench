# Agent Tool Metadata

这里放 Agent 控制面可见的外部 tool metadata，例如 `*.tool.yaml` 或 `<name>/tool.yaml`。

本目录只声明工具目录、schema、metadata、capability 标签和可见面；真实调用、危险 capability 校验和外部命令执行归外部 Go `sn-cli`。

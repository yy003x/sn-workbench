# Memory

`memory/` 只保存会影响未来判断的长期记忆。

## 文件

- `summary.md`：启动摘要和当前项目状态。
- `<project>/memory/`：项目域内会影响后续判断的稳定事实。
- `documents/insights/`：经确认的可复用判断框架，不与 memory 重复存储。

## 规则

- 不存原始对话、日志、事件流、secret 或临时任务材料。
- 普通文档写 `documents/`；一次性交付写 `outputs/`；运行态写 `runs/`；任务语义记录写 `history/tasks/`。
- `history/tasks/` 不复制进 memory；只有跨任务仍稳定且会改变未来行为的结论才进入 memory、rules、skills 或 insights。
- 不确定是否长期有效时，不写入 memory。

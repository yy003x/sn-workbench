# @snw/editor：编辑器 ACP 桥

`sn-workbench acp --agent <执行器>` 在 stdio 上扮演一个 ACP agent，供 Zed 等支持 ACP 的编辑器使用。
会话、审批和历史都由 sn-workbench 服务管理：在编辑器里开的会话，网页里也能看到和接着用。

使用前先启动服务：`sn-workbench start`。

## 在 Zed 里配置

在 Zed 的 `settings.json` 里加一个 `agent_servers` 条目，每个执行器一个：

```json
{
  "agent_servers": {
    "sn-workbench (claude)": {
      "type": "custom",
      "command": "sn-workbench",
      "args": ["acp", "--agent", "claude"],
      "env": {}
    }
  }
}
```

`command` 要能在 PATH 里找到，否则写 `bin/sn-workbench` 的绝对路径。

## 参数

| 参数 | 说明 |
|---|---|
| `--agent <id>` | 必填。用哪个执行器，id 见网页的执行器页 |
| `--mode <权限档>` | 新会话的权限档：`read-only`、`workspace-write`、`ask`（默认）、`full-access` |
| `--verbose` | 在 stderr 输出调试日志 |
| `-h`、`--help` | 显示用法 |

`sn-workbench` 自己的参数写在 `acp` 前面，例如 `sn-workbench --data-dir <目录> acp --agent claude`。

## 对应关系

- 编辑器里的模式就是服务层的权限档；配置项只有模型和思考强度（执行器支持时）。
- 会话列表只列出这个执行器的会话，给了工作目录时再按工作目录过滤。
- 加载会话时按顺序回放历史，包括你发过的指令。
- stdout 只传 ACP 消息，日志写 stderr。

## 限制

- 轮次之外的 update 不实时转发。例如会话启动后执行器发来的命令列表，要重新加载会话才看得到。
- 在网页里改了权限档或模型，已经打开的编辑器不会收到通知。
- 编辑器传来的 MCP 服务器会被忽略：执行器用什么工具由服务层的配置决定。
- 不支持图片和音频输入。
- 取消只作用于这个编辑器发起的轮次。编辑器断开时，正在运行的轮次在服务层继续，可以在网页里查看。

# Content Runtime

司南的内容命令支持草稿生成、组装计划、媒体探测和渲染、审核凭证及发布包。使用以下命令查看参数或预览草稿。

```bash
.bin/agent_python content-runtime --help
.bin/agent_python content-runtime --project global text draft --brief "亲子阅读" --platform moments
```

持久写入需要已登记的项目、对应输出权限和显式的 --allow-write。发布包校验来源、审核凭证和目标摘要。产物结构见 [内容产物契约](conf/content-artifact-v1.schema.json)。

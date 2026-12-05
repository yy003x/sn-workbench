# Web Tests

使用 Node.js 原生 node:test 与 TypeScript type stripping，无新增测试框架。

```bash
.bin/agent_python web test
.bin/agent_python web typecheck
.bin/agent_python web build
```

覆盖能力门禁、错误分类、POST 不重放、scope 请求中止／迟到结果、游标失效刷新、
uint64 sequence、SSE 重连／去重／回收及终态回读失败。浏览器场景是另一项验收，不由这些测试替代。

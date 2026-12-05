# API Tests

API 契约测试使用当前源码、离线 fixtures 和 TestClient：

```bash
.bin/agent_python -m unittest discover -s apps/api/tests -p 'test_*.py'
.bin/agent_python -m unittest apps.agent.tests.test_terminal_receipts
```

未指定 SN_CLI_BIN 时，4 项真实进程测试明确跳过，不属于端到端通过。
显式二进制运行方式、隔离数据／TLS 条件见 [Runtime 集成说明](../docs/runtime-integration.md)。
完整交付要求真实集成零跳过、实际 terminal readback 和浏览器证据。

修改后按实际文件运行 validation_selector；不要把 scripts/validate.sh --quick 当作默认单批门禁。

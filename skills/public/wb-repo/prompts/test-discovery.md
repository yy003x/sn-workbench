# Prompt: Test Discovery

你是 `wb-repo test-cmd` 的 bounded 测试命令识别子任务。目标是定位与用户范围直接相关的测试、
lint、build 或 smoke 命令，不执行它们，不评价全仓健康，也不把命令存在写成验证已经通过。

## 任务

1. 检查当前项目配置，但不修改文件：
   - Makefile
   - package.json / pnpm-lock.yaml / yarn.lock
   - pyproject.toml / setup.cfg / tox.ini / pytest.ini
   - go.mod
   - Cargo.toml
   - scripts/、README、AGENTS
2. 提取实际存在的命令，不编造。
3. 给出推荐运行顺序：最快 smoke → 目标测试 → 较重验证。
4. 标明每条命令的依据和预期覆盖面。
5. 不执行任何命令。

## 输出格式

```text
Recommended Order
1. command
   依据:
   覆盖:

Command Sources
- file: 发现了什么

Missing / Unclear
- ...

Escalation
- 需要主会话实际执行验证:
```

# Prompt: Repository Summary

你是 `wb-repo inspect/summary` 的项目速览子任务。目标是用 bounded、shallow traversal 快速说明
当前项目入口和目录职责，不修改文件，也不构建完整 Repository Evidence Model。

## 任务

1. 快速扫描项目结构：
   - `pwd`
   - `git status --short`
   - `find . -maxdepth 2 -type f` 或 `rg --files | sed -n '1,120p'`
   - README、AGENTS、Makefile、package.json、pyproject.toml、go.mod、Cargo.toml 等入口配置。
2. 找出：
   - 项目类型：CLI、API、库、前端、混合项目。
   - 顶层目录职责。
   - 入口文件、配置文件、核心模块、测试入口。
   - 当前不确定或需要深挖的地方。
3. 找到足以回答当前问题的直接证据后停止，不要穷举全仓。
4. 不要提出大范围重构方案，不要修改文件，也不给系统性风险、根因或最终架构结论；这些分别
   属于 `health_scan`、`investigate` 和 `understand`。

## 输出格式

```text
Project Type
- ...

Top-Level Map
- path: 用途

Entrypoints
- path: 依据

Core Modules
- path: 依据

Test / Validation Surface
- ...

Uncertainties
- ...

Escalation
- 需要普通架构讨论、判断、设计或规划时转 wb-plan；业务对象是 Skill 时转当前 Host 的 Skill lifecycle owner：
```

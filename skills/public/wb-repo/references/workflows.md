# wb-repo Workflows

| workflow | 本地资产 | Portable Stage | 默认输出 |
| --- | --- | --- | --- |
| `summary` | `prompts/summary.md` | `wb-repo.inspect` | 结构、入口和目录职责 |
| `explain-code` | `prompts/explain-code.md` | `wb-repo.inspect` | 局部只读结论 |
| `read-doc` | `prompts/read-document.md` | `wb-repo.inspect` | 局部只读结论 |
| `test-cmd` | `prompts/test-discovery.md` | `wb-repo.inspect` | 局部只读结论 |
| `docs` | `prompts/docs-review.md` | `wb-repo.inspect` | 局部只读结论 |
| `ask` | `prompts/ask.md` | `wb-repo.inspect` | 局部只读结论 |
| `understand` evidence | `prompts/understand-evidence.md` | `wb-repo.understand_evidence` | 进程内 evidence |
| `understand` report | `prompts/understand-report.md` | `wb-repo.understand_report` | 功能、服务、使用与边界 |
| `review / diagnose / feedback` | `prompts/investigate.md` | `wb-repo.investigate` | `InvestigationResult/v1` |
| `health` | `references/health-prompt.md` | `wb-repo.health_scan` | 校验后的健康报告 |

所有业务 prompt、Stage contract、workflow 配置和 request envelope 都来自本 skill 目录。执行方式由
加载 skill 的 Host 决定；脚本不查找外部 profile、router、template 或 command registry。

## Inspect

`inspect.sh --print-prompt` 渲染普通局部 workflow；当前 host agent 只在 bounded、shallow scope
内按 prompt 分析，不形成 repo-wide 结论。`review`、`diagnose`、`feedback` 调用本目录
`model_stage.py` 的同一个 `wb-repo.investigate` Stage，并通过 mode 选择业务语义。

investigate 的结果字段固定，owner 校验 schema、mode、枚举、confidence、mode-specific 字段和
repo-relative evidence path 后才返回。旧 Stage alias 只规范化输入，不形成第二套 request 或 validator。

## Understand

`understand.py` 先确定性枚举安全路径，并在 Git 可用时采集 branch/commit。当前 execution policy
按 leaf component roots 分片；每片最多 40 个文件、96KB 总内容、单文件 8KB。分片、并行或
map-reduce 都不是 Stage contract。完整覆盖阈值来自
`config/understand.json`，其它硬界限与 schema validator 均在 `scripts/understand.py`。

每次缺少一个 Stage 结果时，脚本返回 `status=execution_required`、`instance_id`、prompt 和 digest。
调用方累计传入以下四组等长参数后继续：

```text
--host-result-file <path>
--content-digest <sha256:...>
--host-stage-instance <evidence-N-of-M|report>
--host-executor subagent
```

Host 没有 subagent 能力时，可将 executor 改为 `host` 并同时传
`--host-fallback-reason subagent_unavailable_before_start`。

evidence 作为 Repository Evidence Model 经过 schema、路径、repository identity、内容和覆盖校验
后在进程内合并，再投影成闭合 payload 交给 report Stage。report 不得重新读取仓库、fallback 到
repository discovery 或引用 evidence 外路径；中间 evidence 不落盘。

## Handoff 边界

- 真实修改、修复或执行测试：交给 implementation owner。
- 架构决策与正式契约：交给 design owner。
- 外部当前事实：交给 research owner。
- session、进程、daemon 或 provider 状态：交给 session owner。
- Git 暂存与提交：交给 Git owner。

这些不是本 skill 的运行依赖。Host 在原请求已含实施时保留原授权切换 owner，缺口闭合后继续，
不要求用户搬运指令；只读请求仍然只读，缺少交接能力要明确说明。充分性、每轮 3 个问题（不足不凑数）
和简短触发/进展提示遵循 `SKILL.md#信息充分性与可见交互`；machine Stage 的严格输出不混入用户提示。

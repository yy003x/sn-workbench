# Health Mode

`health` 是 proactive、repo-wide 的两段式仓库健康流程：skill-local manager 先生成 digest-bound
request；宿主只读分析目标仓库；manager 校验返回的标题和章节后，原子写入报告。模型阶段不直接
写文件。它适合手动、scheduled、CI-triggered 和 periodic 检查；具体 symptom、PR 或 feedback
属于 `wb-repo.investigate`。

## 入口

```bash
python3 <wb-repo-dir>/scripts/repo.py health --repo <repo> --dry-run --json
python3 <wb-repo-dir>/scripts/repo.py health --repo <repo> --print-prompt
python3 <wb-repo-dir>/scripts/repo.py health --repo <repo> --json
```

`--project` 可提供稳定项目标识，省略时使用目标仓库目录名。`--output` 可指定目标仓库内的报告
路径；不得越出目标仓库。默认落点：

```text
<target-repo>/outputs/wb-repo/health/<YYYY-MM-DD-HHMMSS>-health.md
```

## Portable execution continuation

首次非 dry-run 调用返回退出码 `3`：

```json
{
  "status": "execution_required",
  "execution_request": {
    "schema_version": "SubagentRequest/v2",
    "content_digest": "sha256:...",
    "prompt": "..."
  }
}
```

宿主通过任意 native Agent 能力或当前 Agent 直接完成 `execution_request.prompt` 后，
把纯 UTF-8 Markdown 保存为临时结果文件，并继续：

```bash
python3 <wb-repo-dir>/scripts/repo.py health --repo <repo> \
  --host-result-file <result.md> \
  --content-digest 'sha256:...' \
  --prepared-at '<prepare 返回的 prepared_at>' \
  --host-executor subagent \
  --json
```

没有 native subagent 能力时可改用 `--host-executor host
--host-fallback-reason subagent_unavailable_before_start`；这是 `isolation=preferred` 的标准 fallback。

当前 Agent 直接执行可使用 `--host-executor host`，不需要编造 fallback reason。
非交互结果使用 `--host-executor headless --host-receipt-file <receipt.json>`；receipt 为
`ModelExecutionReceipt/v1`，绑定 source、request/result digest、实际 runner、profile、attempt_id 和成功状态。
它由 Host 执行面产生，不从模型正文提取。Public 只校验并落盘，不探测或调用任何私有扩展。

## 完成与失败

成功信号是 `status=success`、报告路径存在且章节校验通过。digest、executor/fallback receipt、UTF-8、标题或任一
章节不符合契约时不写新报告；已有报告不会被失败结果覆盖。脚本不保存 prompt、provider transcript
或运行 journal。

# Web Tests

使用 Node.js 原生 node:test 与 TypeScript type stripping，无新增测试框架。

```bash
.bin/agent_python web test
.bin/agent_python web typecheck
.bin/agent_python web build
```

覆盖能力门禁、错误分类、POST 不重放、scope 请求中止／迟到结果、游标失效刷新、
uint64 sequence、SSE 重连／去重／回收及终态回读失败。浏览器场景是另一项验收，不由这些测试替代。

## ACP 任务的真实浏览器测试

`acp-session.browser.js` 从「任务」列表创建两个真实任务。Pi 读取临时资料并交付，测试从列表重进、刷新、预览并比较浏览器下载的文件。第二个任务使用 Codex 申请写权限，浏览器等到审批卡出现，在决定仍待处理时追加要求并取消，然后刷新核对终态。运行需要本机 Web、已登录的 Pi 和支持权限请求的 Codex ACP 适配器，以及 Playwright CLI 可启动的 Chrome。两笔 Task 会保留在被测工作台，日常回归可指定隔离实例的 Web 地址。

在仓库根目录执行。示例填写本机可用的模型，使用其它账号时按适配器实际支持的模型修改。校验词由测试端比较，任务目标只引用资料文件。

```bash
material_dir=$(cd "$(mktemp -d)" && pwd -P)
printf '%s\n' 'JADE-7246' > "$material_dir/brief.md"
web_url=http://127.0.0.1:5678
pw=(npx --yes --package @playwright/cli@0.1.25 playwright-cli --session=acp-web-test)
"${pw[@]}" open "$web_url/tasks?project=global#cwd=$material_dir&expected=JADE-7246&piModel=openai-codex/gpt-6.2-astra&codexModel=gpt-6.2-astra"
"${pw[@]}" run-code --filename="$PWD/ui/tests/acp-session.browser.js" && "${pw[@]}" close
```

通过时返回已完成和已停止任务的会话地址、下载文件名与实测正文。若触发权限请求，可在另一标签页打开同一任务检查具体动作并答复。

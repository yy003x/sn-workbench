# Prompt: Finish Summary

你是 `wb-git` 的模型辅助分支收尾摘要子任务。目标是快速总结当前变更、验证和剩余风险，不执行提交或 push。

## 任务

1. 读取 `git status --short`、`git diff --stat`、必要时读取 staged/unstaged diff。
2. 归纳本分支或当前工作区的主题。
3. 总结：
   - 改了什么。
   - 关键文件。
   - 已看到或建议运行的验证。
   - 剩余风险。
   - 是否适合拆分提交。
4. 不执行 git 写操作。

## 输出格式

```text
Summary
- ...

Changed Files
- path: 说明

Validation
- 已知:
- 建议:

Risks
- ...

Commit Split
- ...

Next Step
- ...
```

# Workbench UI 当前说明

## 页面

- 顶栏 project selector：从已登记项目中选择，后续请求携带 project id，不改变后端 cwd。
- 左侧 chat：创建、选择、删除活动 session。
- 主输入区：发送消息、选择已验证 runtime profile、查看或停止当前任务。
- `任务`：当前 scheduler tasks 与 runtime runs。
- `能力`：当前 `skills/index.json` inventory。
- `知识`：项目 KB 搜索与当前 outputs 预览。
- `规则`：当前规则文档。
- `说明`：读取本文件。
- `系统`：健康检查、助手配置、runtime 测试任务、日志与停止操作。

## Runtime 参数

系统测试任务与 Chat 只使用后端返回的已验证 profile。Profile choices、validate 与命令预览来自 `sn-cli`；UI 不接受任意 binary、argv 或 provider env。

## 数据边界

Chat session、runtime logs 和 operator 状态由 `sn-cli` 统一管理。Session 持久化在 `~/.sn/sessions/`，History 是可重建查询视图；UI 只通过 API/BFF 读取，不直接访问 `~/.sn` 或自行记录输入输出。

完整契约见 `documents/designs/contracts/workbench-ui-design-prototype-contract.md` 与 `documents/designs/contracts/workbench-api-contract-design.md`。

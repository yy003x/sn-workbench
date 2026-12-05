# Script Ownership and Adapters

## Skill-local 脚本

适合放在当前 Skill：专属解析器、prompt renderer、schema validator、fixture evaluator、结果规范化器。
脚本必须从 `__file__` 解析资源，支持在临时目录复制后运行，并把输出写到调用方显式提供的位置。

## 不属于 Source 的内容

- 宿主全局安装器、共享 session runtime、账号凭证和机器级配置；
- 另一个业务 owner 的实现；
- 运行日志、缓存、临时 transaction 和用户数据；
- 只在一个私有仓库存在且未通过 adapter 注入的模块。

## Adapter contract

Adapter 可以提供 discovery root、execution transport、project binding、data root 和 host-specific metadata。
它必须：

1. 显式声明 capability，缺失时 fail closed 或回退到宿主原生能力；
2. 不修改业务 prompt、授权或完成语义；
3. 对写入做 preflight、精确 target、原子替换、receipt 和 readback；
4. 只清理 receipt 明确拥有的投影，不采用或删除未知第三方资产；
5. 多宿主同步先全部 preflight，再开始任何写入，避免半批次成功。

Source 验证与 adapter 验证分开报告。

## 本地 release adapter

`scripts/package_skill.py` 只负责确定性打包和生成 release metadata：它不连接网络、不登记 registry、
不安装到 Host，也不把 publisher、version 或徽章写回 `SKILL.md`。同一 output-dir 的 name/version
现有产物内容不同时必须拒绝覆盖；真实 Hub API、认证、搜索、签名与发布回读由未来独立 adapter
定义。为避免 archive 解压语义与跨平台 target 漂移，release bundle 只接受实际 Source 目录中的
普通文件，拒绝 projection 目录和包内 symlink；ZIP 使用固定顺序、时间、权限和无压缩 entry，避免
运行时压缩库差异改变 digest。

import { defineConfig } from "vitest/config";

/**
 * e2e：用构建好的 bin/sn-workbench、编辑器桥和 mock 执行器（先运行 make build）。
 * 每个文件启动一个临时服务，串行执行。
 */
export default defineConfig({
  test: {
    include: ["e2e/**/*.test.ts"],
    testTimeout: 60_000,
    hookTimeout: 60_000,
    fileParallelism: false,
  },
});

import { defineConfig } from "vitest/config";

/**
 * 端到端测试：用 startTestServer 在临时目录里启动真实的服务（mock 执行器），
 * 再通过 bin/sn-workbench 运行 run，或让 TUI 接上这个服务。需要先 make build。
 */
export default defineConfig({
  test: {
    include: ["e2e/**/*.e2e.test.{ts,tsx}"],
    testTimeout: 90_000,
    hookTimeout: 60_000,
    fileParallelism: false,
  },
});

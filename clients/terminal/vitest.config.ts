import { defineConfig } from "vitest/config";

/** 单元测试：只跑 src 下的测试，用假的 api-client，不需要服务和构建产物。 */
export default defineConfig({
  test: {
    include: ["src/**/*.test.{ts,tsx}"],
    testTimeout: 10_000,
  },
});

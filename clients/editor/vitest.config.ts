import { defineConfig } from "vitest/config";

/** 单元测试：只跑 src 里的测试；e2e 见 vitest.e2e.config.ts。 */
export default defineConfig({
  test: {
    include: ["src/**/*.test.ts"],
  },
});

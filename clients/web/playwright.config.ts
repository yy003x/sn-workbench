/**
 * Playwright：网页冒烟（e2e/smoke.spec.ts）和用户示例（e2e/user-example.spec.ts）。
 *
 * - 冒烟：全局 setup 用临时数据目录启动测试服务（mock 执行器），浏览器通过 TCP 访问嵌入在可执行文件里的网页。
 *   先运行 `make build`（`make e2e-web` 会自动构建）。
 * - 用户示例：只在 SNW_E2E_USER=1 时运行，连接已经在运行的真实服务（`make start`），会产生费用。
 *
 * 浏览器用本机 Chrome。截图和 Playwright 的输出都写到系统临时目录（见 e2e/support.ts 的 outputRoot），不写进仓库。
 */
import path from "node:path";
import { defineConfig } from "@playwright/test";
import { outputRoot } from "./e2e/support";

export default defineConfig({
  testDir: "./e2e",
  testMatch: /.*\.spec\.ts$/,
  outputDir: path.join(outputRoot(), "test-results"),
  globalSetup: "./e2e/global-setup.ts",
  fullyParallel: false,
  workers: 1,
  retries: 0,
  forbidOnly: true,
  reporter: [["list"]],
  timeout: 180_000,
  expect: { timeout: 20_000 },
  use: {
    channel: "chrome",
    headless: true,
    viewport: { width: 1440, height: 900 },
    deviceScaleFactor: 1,
    locale: "zh-CN",
    colorScheme: "light",
    actionTimeout: 15_000,
    navigationTimeout: 15_000,
    screenshot: "only-on-failure",
    trace: "retain-on-failure",
  },
});

import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import { defineConfig } from "vitest/config";
import { createApiProxy, devHost, devPort } from "./dev-proxy.ts";

export default defineConfig(async ({ command, isPreview }) => ({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { "@": path.resolve(import.meta.dirname, "src") },
  },
  server: {
    host: devHost,
    port: devPort,
    strictPort: true,
    cors: false,
    // 构建、预览和 Vitest 不接触运行中的服务。
    proxy: command === "serve" && !isPreview && !process.env.VITEST
      ? { "^/(api|auth)(/|\\?|$)": await createApiProxy() }
      : undefined,
  },
  build: {
    outDir: "dist",
    emptyOutDir: true,
    chunkSizeWarningLimit: 1500,
  },
  test: {
    environment: "jsdom",
    include: ["tests/**/*.test.{ts,tsx}"],
    setupFiles: ["./tests/setup.ts"],
    restoreMocks: true,
  },
}));

import { readFileSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import tailwindcss from "@tailwindcss/vite";
import react from "@vitejs/plugin-react";
import type { ProxyOptions } from "vite";
import { defineConfig } from "vitest/config";

/** 开发时代理到的服务地址（服务层的默认 TCP 监听地址）。 */
const API_TARGET = "http://127.0.0.1:8790";

/** 数据目录：SN_WORKBENCH_HOME，没有就用 ~/.sn/workbench。 */
function dataDir(): string {
  const env = process.env.SN_WORKBENCH_HOME?.trim();
  if (!env) return path.join(homedir(), ".sn", "workbench");
  if (env === "~") return homedir();
  return env.startsWith("~/") ? path.join(homedir(), env.slice(2)) : path.resolve(env);
}

/** 每个请求都重新读取 token：服务重启换了 token 也不用重启开发服务器。读不到时不带（服务会返回 401）。 */
function readToken(): string | null {
  try {
    return readFileSync(path.join(dataDir(), "token"), "utf8").trim() || null;
  } catch {
    return null;
  }
}

/** 开发服务器的 /api、/auth 代理：带上 token，改写 Origin，事件流不缓冲。 */
export function createApiProxy(target: string = API_TARGET): ProxyOptions {
  return {
    target,
    // Host 改成服务的地址，服务只接受 loopback 的 Host
    changeOrigin: true,
    configure(proxy) {
      proxy.on("proxyReq", (proxyReq) => {
        const token = readToken();
        if (token) proxyReq.setHeader("Authorization", `Bearer ${token}`);
        // 写请求的 Origin 必须和服务同源
        if (proxyReq.getHeader("origin")) proxyReq.setHeader("Origin", target);
      });
      proxy.on("proxyRes", (proxyRes) => {
        // 事件流逐条转发，不缓冲、不压缩
        if (String(proxyRes.headers["content-type"] ?? "").startsWith("text/event-stream")) {
          proxyRes.headers["cache-control"] = "no-cache, no-transform";
          proxyRes.headers["x-accel-buffering"] = "no";
        }
      });
    },
  };
}

const apiProxy = createApiProxy();

export default defineConfig({
  plugins: [react(), tailwindcss()],
  resolve: {
    alias: { "@": path.resolve(import.meta.dirname, "src") },
  },
  server: {
    host: "127.0.0.1",
    port: 5679,
    strictPort: true,
    proxy: { "/api": apiProxy, "/auth": apiProxy },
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
});

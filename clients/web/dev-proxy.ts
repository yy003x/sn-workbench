import type { IncomingHttpHeaders } from "node:http";
import { isIPv4 } from "node:net";
import { defaultDataDir, readEndpoint, readToken } from "@snw/api-client/node";
import type { ProxyOptions } from "vite";

export const devHost = "127.0.0.1";
export const devPort = 5679;
const host = `${devHost}:${devPort}`;
const origin = `http://${host}`;

export function fromDevPage(method: string | undefined, headers: IncomingHttpHeaders): boolean {
  if (headers.host !== host) return false;
  const site = headers["sec-fetch-site"];
  if (site !== undefined && site !== "same-origin") return false;
  if (headers.origin !== undefined) return headers.origin === origin;
  // 同源 GET（包括 EventSource）可能没有 Origin。写请求必须明确带上开发页的 Origin。
  if (method !== "GET" && method !== "HEAD") return false;
  return site === "same-origin" || headers.referer?.startsWith(`${origin}/`) === true;
}

async function apiTarget(dir: string): Promise<string> {
  const { tcp } = await readEndpoint(dir);
  if (!tcp) throw new Error("服务没有开启 TCP 监听，无法启动网页开发代理");
  const match = /^(\[::1\]|127\.[\d.]+):(\d+)$/.exec(tcp);
  if (!match || (match[1] !== "[::1]" && !isIPv4(match[1])) || Number(match[2]) < 1 || Number(match[2]) > 65535) {
    throw new Error("endpoint.json 中的 TCP 地址必须是带端口的回环地址");
  }
  return `http://${tcp}`;
}

export async function createApiProxy(dir = defaultDataDir()): Promise<ProxyOptions> {
  const target = await apiTarget(dir);
  return {
    target,
    changeOrigin: true,
    async bypass(req, res) {
      if (!res) return false;
      if (!fromDevPage(req.method, req.headers)) {
        res.writeHead(403).end("Forbidden");
        return req.url ?? "/";
      }
      try {
        // 令牌可能轮换。重新核对同一数据目录的地址，避免把新令牌发给旧端口。
        const token = await readToken(dir);
        if (await apiTarget(dir) !== target) throw new Error("服务地址已变化，请重启 make web-dev");
        req.headers.authorization = `Bearer ${token}`;
        if (req.headers.origin) req.headers.origin = target;
      } catch (err) {
        res.writeHead(503, { "Content-Type": "text/plain; charset=utf-8" }).end((err as Error).message);
        return req.url ?? "/";
      }
    },
    configure(proxy) {
      proxy.on("proxyRes", (response) => {
        if (String(response.headers["content-type"] ?? "").startsWith("text/event-stream")) {
          response.headers["cache-control"] = "no-cache, no-transform";
          response.headers["x-accel-buffering"] = "no";
        }
      });
    },
  };
}

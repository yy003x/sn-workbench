/**
 * Node 专用入口：通过 `endpoint.json` 找到服务，默认走 Unix socket（免 token），也可以走 TCP（带 token）。
 * 只给 TUI、run 命令和编辑器桥用；undici 不会进入浏览器包。
 */
import { readFile } from "node:fs/promises";
import { homedir } from "node:os";
import path from "node:path";
import { Agent, fetch as undiciFetch, type Dispatcher } from "undici";
import { createWorkbenchClient, type FetchLike, type WorkbenchClient } from "./client.js";
import { streamSessionEvents, type NodeEventSubscription, type NodeSubscribeOptions } from "./node-events.js";

export { streamSessionEvents } from "./node-events.js";
export type { NodeEventSubscription, NodeSubscribeOptions, StreamResult } from "./node-events.js";

/** 走 Unix socket 时请求地址的主机名；服务层不校验 Unix socket 上的 Host。 */
export const UNIX_BASE_URL = "http://local";

/** `<数据目录>/endpoint.json` 的内容，由 `serve` 启动后写入、退出时删除。 */
export interface Endpoint {
  /** Unix socket 的绝对路径 */
  unix: string;
  /** 实际的 TCP 监听地址（host:port）；没有开 TCP 时为空字符串 */
  tcp: string;
  pid: number;
  version: string;
  started_at: string;
}

export interface ConnectOptions {
  /** 数据目录；默认 `SN_WORKBENCH_HOME`，没有时为 `~/.sn/workbench`。 */
  dataDir?: string;
  /** 为 true 时走 endpoint 里的 TCP 地址，并从 `<数据目录>/token` 读取 token。 */
  tcp?: boolean;
  /** 读取 `SN_WORKBENCH_HOME` 用的环境变量，默认 `process.env`。 */
  env?: NodeJS.ProcessEnv;
}

export type ConnectionSubscribeOptions = Omit<NodeSubscribeOptions, "baseUrl" | "sessionId" | "fetch" | "headers">;

export interface Connection {
  readonly transport: "unix" | "tcp";
  /** `http://local`（Unix socket）或 `http://<tcp 地址>`。 */
  readonly baseUrl: string;
  readonly dataDir: string;
  readonly endpoint: Endpoint;
  readonly client: WorkbenchClient;
  /** 走同一条连接、带好认证头的 fetch，供 openapi-fetch 之外的请求使用。 */
  readonly fetch: FetchLike;
  /** 订阅会话事件（SSE），断线自动续传。 */
  subscribe(sessionId: string, options: ConnectionSubscribeOptions): NodeEventSubscription;
  /** 关闭连接池。 */
  close(): Promise<void>;
}

/** 服务没有在运行（找不到 endpoint.json）。 */
export class NotRunningError extends Error {
  readonly dataDir: string;

  constructor(dataDir: string, options?: { cause?: unknown }) {
    super(`sn-workbench 服务没有运行（${path.join(dataDir, "endpoint.json")} 不存在）：先运行 sn-workbench start`, options);
    this.name = "NotRunningError";
    this.dataDir = dataDir;
  }
}

/** 数据目录的默认值：`SN_WORKBENCH_HOME`，没有时为 `~/.sn/workbench`。 */
export function defaultDataDir(env: NodeJS.ProcessEnv = process.env): string {
  const fromEnv = env.SN_WORKBENCH_HOME?.trim();
  if (fromEnv) return path.resolve(expandHome(fromEnv));
  return path.join(homedir(), ".sn", "workbench");
}

/** 读取并校验 `<dataDir>/endpoint.json`；文件不存在时抛出 {@link NotRunningError}。 */
export async function readEndpoint(dataDir: string): Promise<Endpoint> {
  let text: string;
  try {
    text = await readFile(path.join(dataDir, "endpoint.json"), "utf8");
  } catch (error) {
    if ((error as NodeJS.ErrnoException).code === "ENOENT") throw new NotRunningError(dataDir, { cause: error });
    throw error;
  }
  return parseEndpoint(text);
}

/** 解析 endpoint.json 的内容。 */
export function parseEndpoint(text: string): Endpoint {
  let value: unknown;
  try {
    value = JSON.parse(text);
  } catch (error) {
    throw new Error(`endpoint.json 不是合法的 JSON：${(error as Error).message}`);
  }
  const ep = value as Partial<Endpoint> | null;
  if (!ep || typeof ep !== "object" || typeof ep.unix !== "string" || ep.unix === "") {
    throw new Error("endpoint.json 缺少 unix 字段");
  }
  return {
    unix: ep.unix,
    tcp: typeof ep.tcp === "string" ? ep.tcp : "",
    pid: typeof ep.pid === "number" ? ep.pid : 0,
    version: typeof ep.version === "string" ? ep.version : "",
    started_at: typeof ep.started_at === "string" ? ep.started_at : "",
  };
}

/** 读取 `<dataDir>/token`（十六进制字符串）。 */
export async function readToken(dataDir: string): Promise<string> {
  const token = (await readFile(path.join(dataDir, "token"), "utf8")).trim();
  if (!token) throw new Error(`${path.join(dataDir, "token")} 是空文件`);
  return token;
}

/**
 * 把 openapi-fetch 传来的 `Request` 转成 undici 的 fetch 调用：全局 Request 和 undici 包里的
 * Request 不是同一个类，不能直接交给 undici 的 fetch。`dispatcher` 决定走 Unix socket 还是 TCP。
 */
export function createUndiciFetch(dispatcher: Dispatcher, headers?: Record<string, string>): FetchLike {
  return async (input: Request): Promise<Response> => {
    const merged = new Headers(input.headers);
    for (const [name, value] of Object.entries(headers ?? {})) merged.set(name, value);
    const body = input.body === null ? undefined : new Uint8Array(await input.arrayBuffer());
    const response = await undiciFetch(input.url, {
      method: input.method,
      headers: [...merged],
      body,
      redirect: input.redirect,
      signal: input.signal,
      dispatcher,
    });
    return response as unknown as Response;
  };
}

/**
 * 连接正在运行的服务。默认走 Unix socket（`Agent({connect:{socketPath}})`，baseUrl 为 `http://local`）；
 * `tcp: true` 时走 endpoint 里的 TCP 地址，并带上 `Authorization: Bearer <token>`。
 * 不会发出请求：服务是否健康由调用方自己检查（例如 `client.health()`）。
 */
export async function connect(options: ConnectOptions = {}): Promise<Connection> {
  const dataDir = options.dataDir ? path.resolve(expandHome(options.dataDir)) : defaultDataDir(options.env);
  const endpoint = await readEndpoint(dataDir);
  // 长时间的 ?wait= 请求和 SSE 都可能很久没有响应头或数据：关掉 undici 的默认超时，
  // SSE 的存活由订阅自己的空闲检测负责。
  const timeouts = { headersTimeout: 0, bodyTimeout: 0 };
  let transport: "unix" | "tcp";
  let baseUrl: string;
  let dispatcher: Agent;
  let headers: Record<string, string> | undefined;
  if (options.tcp) {
    if (!endpoint.tcp) throw new Error("服务没有开 TCP 监听（listen.tcp 为空或使用了 --no-tcp）");
    transport = "tcp";
    baseUrl = `http://${endpoint.tcp}`;
    dispatcher = new Agent(timeouts);
    headers = { Authorization: `Bearer ${await readToken(dataDir)}` };
  } else {
    transport = "unix";
    baseUrl = UNIX_BASE_URL;
    dispatcher = new Agent({ ...timeouts, connect: { socketPath: endpoint.unix } });
  }
  const fetch = createUndiciFetch(dispatcher, headers);
  const client = createWorkbenchClient({ baseUrl, fetch });
  return {
    transport,
    baseUrl,
    dataDir,
    endpoint,
    client,
    fetch,
    subscribe: (sessionId, subscribeOptions) =>
      streamSessionEvents({ ...subscribeOptions, baseUrl, sessionId, fetch }),
    close: () => dispatcher.close(),
  };
}

function expandHome(p: string): string {
  if (p === "~") return homedir();
  if (p.startsWith("~/")) return path.join(homedir(), p.slice(2));
  return p;
}

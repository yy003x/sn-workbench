/**
 * 终端程序用到的输入输出和外部依赖。入口把 process 的标准输入输出、信号和 api-client 的 connect 传进来，
 * 测试换成假的实现，所以 run 和 TUI 都不直接碰 process。
 */
import type { ConnectionSubscribeOptions, NodeEventSubscription } from "@snw/api-client/node";
import type { WorkbenchClient } from "@snw/api-client";

/** 输出流：process.stdout、process.stderr，或测试里的捕获对象。 */
export interface OutputStream {
  write(chunk: string): unknown;
  readonly isTTY?: boolean;
  readonly columns?: number;
  hasColors?(): boolean;
}

/** 输入流：process.stdin，或测试里的 PassThrough。 */
export type InputStream = NodeJS.ReadableStream & { readonly isTTY?: boolean };

/** run 和 TUI 用到的接口调用。类型只取自 api-client 的公开入口。 */
export type ServiceClient = Pick<
  WorkbenchClient,
  | "health"
  | "listAgents"
  | "listSessions"
  | "getSession"
  | "createSession"
  | "updateSession"
  | "createTurn"
  | "getTurn"
  | "cancel"
  | "decidePermission"
  | "closeSession"
>;

export type SubscribeFn = (sessionId: string, options: ConnectionSubscribeOptions) => NodeEventSubscription;

/** 和服务的一条连接：`@snw/api-client/node` 的 Connection 满足这个接口。 */
export interface ServiceConnection {
  readonly transport: "unix" | "tcp";
  readonly client: ServiceClient;
  subscribe: SubscribeFn;
  close(): Promise<void>;
}

export type ConnectFn = (options: { tcp: boolean }) => Promise<ServiceConnection>;

export type SignalName = "SIGINT";

/** 终端程序的全部外部依赖。 */
export interface TerminalIo {
  stdin: InputStream;
  stdout: OutputStream;
  stderr: OutputStream;
  env: NodeJS.ProcessEnv;
  cwd: string;
  connect: ConnectFn;
  /** 注册信号处理函数，返回取消注册的函数。注册后信号不再按默认方式结束进程。 */
  onSignal(signal: SignalName, handler: () => void): () => void;
}

/**
 * 输出流是否使用颜色：FORCE_COLOR 优先，其次 NO_COLOR，最后看是不是支持颜色的终端。
 * 不是终端时一律不用颜色。
 */
export function colorEnabled(stream: OutputStream, env: NodeJS.ProcessEnv): boolean {
  if (!stream.isTTY) return false;
  if ("FORCE_COLOR" in env) return env.FORCE_COLOR !== "0" && env.FORCE_COLOR !== "false";
  if ("NO_COLOR" in env || "NODE_DISABLE_COLORS" in env) return false;
  if (env.TERM === "dumb") return false;
  return stream.hasColors?.() ?? true;
}

/** 读取整个输入流（用于从管道读取指令）。 */
export async function readAll(stream: InputStream): Promise<string> {
  let text = "";
  stream.setEncoding?.("utf8");
  for await (const chunk of stream as AsyncIterable<string | Buffer>) {
    text += typeof chunk === "string" ? chunk : chunk.toString("utf8");
  }
  return text;
}

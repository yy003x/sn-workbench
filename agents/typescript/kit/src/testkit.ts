/**
 * 测试工具：启动一个 ACP agent 子进程，作为客户端与它对话。
 *
 * 记录收到的 `session/update`、审批请求和 fs 调用；审批由 `onPermission` 回答；
 * fs 读写只允许在 `fsRoot` 内（先解析符号链接再判断）。
 */
import { spawn, type ChildProcessWithoutNullStreams } from "node:child_process";
import { lstat, mkdir, readFile, realpath, writeFile } from "node:fs/promises";
import path from "node:path";
import * as acp from "@agentclientprotocol/sdk";
import { nodeToWebReadable, nodeToWebWritable } from "./stdio.js";

/** 回答一次审批请求。 */
export type PermissionHandler = (
  request: acp.RequestPermissionRequest,
) => acp.RequestPermissionResponse | Promise<acp.RequestPermissionResponse>;

export interface SpawnAgentOptions {
  command: string;
  args?: readonly string[];
  cwd?: string;
  /** 子进程的完整环境，不与当前进程合并；省略时继承当前进程的环境。 */
  env?: NodeJS.ProcessEnv;
  /** 省略时按 {@link rejectOnce} 回答。 */
  onPermission?: PermissionHandler;
  /** fs 读写的根目录；省略时拒绝所有 fs 请求，`initialize()` 也不声明 fs 能力。 */
  fsRoot?: string;
}

export interface PermissionRecord {
  request: acp.RequestPermissionRequest;
  /** 回答之前为 undefined。 */
  response: acp.RequestPermissionResponse | undefined;
}

export type FsCall =
  | { method: "fs/read_text_file"; params: acp.ReadTextFileRequest; ok: boolean; error?: string }
  | { method: "fs/write_text_file"; params: acp.WriteTextFileRequest; ok: boolean; error?: string };

export interface AgentExit {
  code: number | null;
  signal: NodeJS.Signals | null;
}

export interface WaitOptions {
  /** 默认 5000。 */
  timeoutMs?: number;
  /** 从 `updates` 的这个下标开始找，默认 0。 */
  from?: number;
}

export interface SpawnedAgent {
  /** SDK 的客户端连接；用 `connection.agent.request(...)` 调用 agent。 */
  connection: acp.ClientConnection;
  child: ChildProcessWithoutNullStreams;
  /** 按到达顺序记录的全部 `session/update`。 */
  updates: acp.SessionNotification[];
  permissions: PermissionRecord[];
  fsCalls: FsCall[];
  /** 子进程退出时完成。 */
  exited: Promise<AgentExit>;
  /** 子进程到目前为止的 stderr。 */
  stderr(): string;
  /** 发 `initialize`；fs 能力按是否给了 `fsRoot` 声明。 */
  initialize(request?: Partial<acp.InitializeRequest>): Promise<acp.InitializeResponse>;
  /** 等待第一条满足条件的 update（包括已经收到的）。 */
  waitForUpdate(
    predicate: (notification: acp.SessionNotification) => boolean,
    options?: WaitOptions,
  ): Promise<acp.SessionNotification>;
  /** 关闭 stdin 等它退出；3 秒后 SIGTERM，再 3 秒后 SIGKILL。可重复调用。 */
  close(): Promise<AgentExit>;
}

export async function spawnAgent(options: SpawnAgentOptions): Promise<SpawnedAgent> {
  const child = spawn(options.command, [...(options.args ?? [])], {
    cwd: options.cwd,
    env: options.env ?? process.env,
    stdio: ["pipe", "pipe", "pipe"],
  });
  await new Promise<void>((resolve, reject) => {
    child.once("spawn", resolve);
    child.once("error", reject);
  });
  // 进程退出后再写 stdin 会报 EPIPE；结果由连接本身体现，这里不让它变成未处理的异常。
  child.on("error", () => {});
  child.stdin.on("error", () => {});

  const exited = new Promise<AgentExit>((resolve) => {
    if (child.exitCode !== null || child.signalCode !== null) {
      resolve({ code: child.exitCode, signal: child.signalCode });
      return;
    }
    child.once("exit", (code, signal) => resolve({ code, signal }));
  });
  let stderrText = "";
  child.stderr.setEncoding("utf8");
  child.stderr.on("data", (text: string) => {
    stderrText += text;
  });

  const updates: acp.SessionNotification[] = [];
  const permissions: PermissionRecord[] = [];
  const fsCalls: FsCall[] = [];
  const listeners = new Set<() => void>();
  const onPermission = options.onPermission ?? rejectOnce;
  const fsRoot = options.fsRoot;

  const app = acp
    .client({ name: "snw-testkit" })
    .onNotification(acp.methods.client.session.update, ({ params }) => {
      updates.push(params);
      for (const listener of listeners) listener();
    })
    .onRequest(acp.methods.client.session.requestPermission, async ({ params }) => {
      const record: PermissionRecord = { request: params, response: undefined };
      permissions.push(record);
      const response = await onPermission(params);
      record.response = response;
      return response;
    })
    .onRequest(acp.methods.client.fs.readTextFile, async ({ params }) => {
      const call: FsCall = { method: "fs/read_text_file", params, ok: false };
      fsCalls.push(call);
      try {
        const file = await resolveInside(requireRoot(fsRoot), params.path);
        const content = sliceLines(await readFile(file, "utf8"), params.line, params.limit);
        call.ok = true;
        return { content };
      } catch (error) {
        call.error = errorMessage(error);
        throw toRequestError(error, params.path);
      }
    })
    .onRequest(acp.methods.client.fs.writeTextFile, async ({ params }) => {
      const call: FsCall = { method: "fs/write_text_file", params, ok: false };
      fsCalls.push(call);
      try {
        const file = await resolveInside(requireRoot(fsRoot), params.path);
        await mkdir(path.dirname(file), { recursive: true });
        await writeFile(file, params.content, "utf8");
        call.ok = true;
        return {};
      } catch (error) {
        call.error = errorMessage(error);
        throw toRequestError(error, params.path);
      }
    });
  const connection = app.connect(
    acp.ndJsonStream(nodeToWebWritable(child.stdin), nodeToWebReadable(child.stdout)),
  );

  let closing: Promise<AgentExit> | undefined;
  const close = (): Promise<AgentExit> => {
    closing ??= (async () => {
      child.stdin.end();
      let exit = await within(exited, 3000);
      if (!exit) {
        child.kill("SIGTERM");
        exit = await within(exited, 3000);
      }
      if (!exit) {
        child.kill("SIGKILL");
        exit = await exited;
      }
      connection.close();
      return exit;
    })();
    return closing;
  };

  const waitForUpdate = (
    predicate: (notification: acp.SessionNotification) => boolean,
    { timeoutMs = 5000, from = 0 }: WaitOptions = {},
  ): Promise<acp.SessionNotification> =>
    new Promise((resolve, reject) => {
      let next = from;
      const check = (): boolean => {
        for (; next < updates.length; next++) {
          const update = updates[next];
          if (update && predicate(update)) {
            finish();
            resolve(update);
            return true;
          }
        }
        return false;
      };
      const timer = setTimeout(() => {
        finish();
        reject(new Error(`waitForUpdate: ${timeoutMs} ms 内没有等到符合条件的 update`));
      }, timeoutMs);
      const listener = () => void check();
      const finish = () => {
        clearTimeout(timer);
        listeners.delete(listener);
      };
      listeners.add(listener);
      check();
    });

  return {
    connection,
    child,
    updates,
    permissions,
    fsCalls,
    exited,
    stderr: () => stderrText,
    initialize: (request = {}) =>
      connection.agent.request(acp.methods.agent.initialize, {
        protocolVersion: acp.PROTOCOL_VERSION,
        clientCapabilities: {
          fs: { readTextFile: fsRoot !== undefined, writeTextFile: fsRoot !== undefined },
          terminal: false,
        },
        clientInfo: { name: "snw-testkit", version: "0.1.0" },
        ...request,
      }),
    waitForUpdate,
    close,
  };
}

/** 选第一个属于给定 kind 的选项（按参数顺序优先）；都没有时回答 cancelled。 */
export function selectOption(...kinds: acp.PermissionOptionKind[]): PermissionHandler {
  return (request) => {
    for (const kind of kinds) {
      const option = request.options.find((candidate) => candidate.kind === kind);
      if (option) {
        return { outcome: { outcome: "selected", optionId: option.optionId } };
      }
    }
    return { outcome: { outcome: "cancelled" } };
  };
}

export const allowOnce: PermissionHandler = selectOption("allow_once");
export const allowAlways: PermissionHandler = selectOption("allow_always");
export const rejectOnce: PermissionHandler = selectOption("reject_once");
export const rejectAlways: PermissionHandler = selectOption("reject_always");
export const cancelPermission: PermissionHandler = () => ({ outcome: { outcome: "cancelled" } });

/** 拼接 `agent_message_chunk` 的文本；给了 sessionId 时只取该会话的。 */
export function messageText(
  updates: readonly acp.SessionNotification[],
  sessionId?: string,
): string {
  return chunkText(updates, "agent_message_chunk", sessionId);
}

/** 拼接 `agent_thought_chunk` 的文本。 */
export function thoughtText(
  updates: readonly acp.SessionNotification[],
  sessionId?: string,
): string {
  return chunkText(updates, "agent_thought_chunk", sessionId);
}

function chunkText(
  updates: readonly acp.SessionNotification[],
  kind: "agent_message_chunk" | "agent_thought_chunk",
  sessionId: string | undefined,
): string {
  let text = "";
  for (const { sessionId: id, update } of updates) {
    if (sessionId !== undefined && id !== sessionId) continue;
    if (update.sessionUpdate === kind && update.content.type === "text") {
      text += update.content.text;
    }
  }
  return text;
}

/**
 * 判断 `target` 是否在 `root` 内，返回解析符号链接后的绝对路径；不在时抛出 -32602。
 * 路径已存在的部分先解析符号链接，不存在的部分原样拼回。
 */
export async function resolveInside(root: string, target: string): Promise<string> {
  if (!path.isAbsolute(target)) {
    throw acp.RequestError.invalidParams({ path: target }, "path must be absolute");
  }
  const realRoot = await realpath(root);
  const resolved = await realpathOfExistingPrefix(path.resolve(target));
  const relative = path.relative(realRoot, resolved);
  if (relative === ".." || relative.startsWith(`..${path.sep}`) || path.isAbsolute(relative)) {
    throw acp.RequestError.invalidParams({ path: target }, "path is outside the fs root");
  }
  return resolved;
}

async function realpathOfExistingPrefix(absolute: string): Promise<string> {
  const missing: string[] = [];
  let current = absolute;
  for (;;) {
    try {
      return path.join(await realpath(current), ...missing.reverse());
    } catch (error) {
      if (!isNotFound(error)) throw error;
      // 指向不存在目标的符号链接：写入时会落到链接目标，无法判断，直接拒绝。
      if (await exists(current)) {
        throw acp.RequestError.invalidParams({ path: absolute }, "dangling symlink");
      }
      const parent = path.dirname(current);
      if (parent === current) return absolute;
      missing.push(path.basename(current));
      current = parent;
    }
  }
}

/** 按 ACP 的 `line`（从 1 开始）和 `limit` 截取文本；两者都没给时返回原文。 */
export function sliceLines(text: string, line?: number | null, limit?: number | null): string {
  if (line == null && limit == null) return text;
  const lines = text.split("\n");
  const start = Math.max(0, (line ?? 1) - 1);
  const end = limit == null ? lines.length : start + Math.max(0, limit);
  return lines.slice(start, end).join("\n");
}

function requireRoot(root: string | undefined): string {
  if (root === undefined) {
    throw acp.RequestError.invalidRequest(undefined, "fs is not available: no fsRoot");
  }
  return root;
}

function toRequestError(error: unknown, file: string): acp.RequestError {
  if (error instanceof acp.RequestError) return error;
  if (isNotFound(error)) return acp.RequestError.resourceNotFound(file);
  return acp.RequestError.internalError({ path: file }, errorMessage(error));
}

function isNotFound(error: unknown): boolean {
  return (error as NodeJS.ErrnoException | undefined)?.code === "ENOENT";
}

async function exists(file: string): Promise<boolean> {
  try {
    await lstat(file);
    return true;
  } catch {
    return false;
  }
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

function within<T>(promise: Promise<T>, ms: number): Promise<T | undefined> {
  return new Promise((resolve) => {
    const timer = setTimeout(() => resolve(undefined), ms);
    void promise.then((value) => {
      clearTimeout(timer);
      resolve(value);
    });
  });
}

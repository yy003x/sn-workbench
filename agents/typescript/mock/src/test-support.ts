// 测试共用的工具，不参与构建（见 tsconfig.build.json 的 exclude）。
import { existsSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { acp } from "@snw/agent-kit";
import {
  spawnAgent,
  type PermissionHandler,
  type SpawnedAgent,
} from "@snw/agent-kit/testkit";
import type { CallRecord } from "./state.js";

/** 构建好的 mock 入口；测试驱动的是它，而不是源码。 */
export const MOCK_MAIN = fileURLToPath(new URL("../dist/main.js", import.meta.url));

export interface Sandbox {
  /** 临时根目录（已解析符号链接）。 */
  root: string;
  /** 会话的工作区。 */
  cwd: string;
  /** SNW_MOCK_STATE_DIR。 */
  stateDir: string;
  cleanup(): void;
}

export function makeSandbox(): Sandbox {
  const root = realpathSync(mkdtempSync(path.join(tmpdir(), "snw-mock-test-")));
  const cwd = path.join(root, "workspace");
  mkdirSync(cwd);
  return {
    root,
    cwd,
    stateDir: path.join(root, "state"),
    cleanup: () => rmSync(root, { recursive: true, force: true }),
  };
}

export interface StartOptions {
  /** 追加的环境变量；子进程只拿到 SNW_MOCK_STATE_DIR 和这里给的变量。 */
  env?: Record<string, string>;
  onPermission?: PermissionHandler;
  /** 默认是工作区；null 表示不提供 fs。 */
  fsRoot?: string | null;
}

/** 启动 mock 并完成 initialize。 */
export async function startMock(sandbox: Sandbox, options: StartOptions = {}): Promise<SpawnedAgent> {
  if (!existsSync(MOCK_MAIN)) {
    throw new Error(`${MOCK_MAIN} 不存在：先运行 make setup 和 make build-agents`);
  }
  const agent = await spawnAgent({
    command: process.execPath,
    args: [MOCK_MAIN],
    cwd: sandbox.cwd,
    env: { SNW_MOCK_STATE_DIR: sandbox.stateDir, ...options.env },
    onPermission: options.onPermission,
    fsRoot: options.fsRoot === null ? undefined : (options.fsRoot ?? sandbox.cwd),
  });
  await agent.initialize();
  return agent;
}

export async function newSession(
  agent: SpawnedAgent,
  cwd: string,
  mcpServers: acp.McpServer[] = [],
): Promise<acp.NewSessionResponse> {
  return agent.connection.agent.request(acp.methods.agent.session.new, { cwd, mcpServers });
}

/** prompt 的回复，带上 mock 额外报告的 usage。 */
export type PromptResult = acp.PromptResponse & {
  usage?: { inputTokens: number; outputTokens: number; totalTokens: number };
};

export function prompt(agent: SpawnedAgent, sessionId: string, text: string): Promise<PromptResult> {
  return agent.connection.agent.request(acp.methods.agent.session.prompt, {
    sessionId,
    prompt: [{ type: "text", text }],
  });
}

/** 期望 promise 以 JSON-RPC 错误失败，返回该错误。 */
export async function rpcError(promise: Promise<unknown>): Promise<acp.RequestError> {
  try {
    await promise;
  } catch (error) {
    if (error instanceof acp.RequestError) return error;
    throw error;
  }
  throw new Error("expected a JSON-RPC error");
}

export function readCalls(stateDir: string): CallRecord[] {
  const file = path.join(stateDir, "calls.jsonl");
  if (!existsSync(file)) return [];
  return readFileSync(file, "utf8")
    .split("\n")
    .filter((line) => line.trim())
    .map((line) => JSON.parse(line) as CallRecord);
}

/** update 的类型序列，便于断言顺序。 */
export function kinds(updates: readonly acp.SessionNotification[]): string[] {
  return updates.map((notification) => notification.update.sessionUpdate);
}

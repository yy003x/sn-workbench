/**
 * 场景实现。指令第一行写 `scenario:<名称> [参数…]` 选择场景，不写时为 echo；
 * 第一行之后的文本是场景的正文（只有 echo 用到）。
 */
import { randomUUID } from "node:crypto";
import { writeSync } from "node:fs";
import path from "node:path";
import { acp, requestPermission, sendUpdate, type PermissionDecision } from "@snw/agent-kit";
import type { SessionState, StateStore } from "./state.js";

/** edit-out 申请编辑的文件，在任何工作区之外。 */
export const OUTSIDE_FILE = "/tmp/snw-mock-outside.txt";
/** edit-in 和 fs-direct 写入的内容。 */
export const EDIT_CONTENT = "written by snw-mock-agent\n";
export const DIRECT_CONTENT = "written by snw-mock-agent (fs-direct)\n";
/** echo 每个片段的最大字符数（按 Unicode 码点）。 */
export const ECHO_CHUNK = 8;
/** usage_update 报告的上下文窗口大小。 */
export const CONTEXT_SIZE = 200_000;
export const SLOW_DEFAULT_MS = 30_000;
export const SLOW_INTERVAL_MS = 100;
export const BURST_COUNT = 100;
export const CRASH_EXIT_CODE = 3;
/**
 * 不是父进程传入、而是进程启动时自己加上的变量，env 场景不列出：
 * macOS 上 Node 链接的 CoreFoundation 会在启动时设置 __CF_USER_TEXT_ENCODING。
 */
export const SELF_INJECTED_ENV: ReadonlySet<string> = new Set(["__CF_USER_TEXT_ENCODING"]);

/**
 * ACP 不稳定版里 PromptResponse 的 usage 字段。TS SDK 2.16.0 的类型里已去掉它，
 * 但 Go SDK（coder/acp-go-sdk v0.20.0）的 PromptResponse.Usage 仍会读取，所以 echo 照样带上。
 */
export interface TokenUsage {
  inputTokens: number;
  outputTokens: number;
  totalTokens: number;
}
export type MockPromptResponse = acp.PromptResponse & { usage?: TokenUsage };

export interface ParsedPrompt {
  /** 场景名称，默认 echo。 */
  scenario: string;
  /** 场景名称后面、以空白分隔的参数。 */
  args: string[];
  /** 正文：有场景行时是第一行之后的文本，没有时是整段指令。 */
  body: string;
  /** 完整的指令文本。 */
  text: string;
}

/** 当前会话在本进程里的状态。 */
export interface ActiveSession {
  state: SessionState;
  running?: AbortController;
}

// 写入会话历史、在 session/load 时回放的 update 类型；用量和模式变化不属于对话内容。
const HISTORY_KINDS = new Set<acp.SessionUpdate["sessionUpdate"]>([
  "user_message_chunk",
  "agent_message_chunk",
  "agent_thought_chunk",
  "tool_call",
  "tool_call_update",
  "plan",
]);

/** 一个进行中的轮次：发 update、请求审批、调用客户端 fs，并把对话内容写入历史。 */
export class Turn {
  constructor(
    readonly client: acp.AgentContext,
    readonly session: ActiveSession,
    readonly store: StateStore,
    readonly signal: AbortSignal,
    readonly clientCapabilities: acp.ClientCapabilities | undefined,
  ) {}

  get sessionId(): string {
    return this.session.state.sessionId;
  }

  get cwd(): string {
    return this.session.state.cwd;
  }

  /** 只写入历史，不发给客户端（用于记录用户的指令）。 */
  remember(update: acp.SessionUpdate): void {
    this.store.appendHistory(this.sessionId, [update]);
  }

  async send(update: acp.SessionUpdate): Promise<void> {
    if (HISTORY_KINDS.has(update.sessionUpdate)) this.remember(update);
    await sendUpdate(this.client, this.sessionId, update);
  }

  /** 一次写入历史，然后不等待地连续发出全部 update，最后等它们写完。 */
  async sendAll(updates: readonly acp.SessionUpdate[]): Promise<void> {
    this.store.appendHistory(
      this.sessionId,
      updates.filter((update) => HISTORY_KINDS.has(update.sessionUpdate)),
    );
    await Promise.all(updates.map((update) => sendUpdate(this.client, this.sessionId, update)));
  }

  text(text: string): Promise<void> {
    return this.send({ sessionUpdate: "agent_message_chunk", content: { type: "text", text } });
  }

  thought(text: string): Promise<void> {
    return this.send({ sessionUpdate: "agent_thought_chunk", content: { type: "text", text } });
  }

  toolCall(toolCall: acp.ToolCall): Promise<void> {
    return this.send({ sessionUpdate: "tool_call", ...toolCall });
  }

  toolUpdate(update: acp.ToolCallUpdate): Promise<void> {
    return this.send({ sessionUpdate: "tool_call_update", ...update });
  }

  plan(entries: acp.PlanEntry[]): Promise<void> {
    return this.send({ sessionUpdate: "plan", entries });
  }

  ask(toolCall: acp.ToolCallUpdate): Promise<PermissionDecision> {
    return requestPermission(this.client, this.sessionId, toolCall);
  }

  /** 经客户端写文件；成功返回 undefined，失败返回错误说明。 */
  async writeFile(file: string, content: string): Promise<string | undefined> {
    if (!this.clientCapabilities?.fs?.writeTextFile) {
      return "client does not support fs/write_text_file";
    }
    try {
      await this.client.request(acp.methods.client.fs.writeTextFile, {
        sessionId: this.sessionId,
        path: file,
        content,
      });
      return undefined;
    } catch (error) {
      return errorMessage(error);
    }
  }

  /** 经客户端读文件。 */
  async readFile(
    file: string,
    line: number | undefined,
    limit: number | undefined,
  ): Promise<{ content: string } | { error: string }> {
    if (!this.clientCapabilities?.fs?.readTextFile) {
      return { error: "client does not support fs/read_text_file" };
    }
    try {
      const response = await this.client.request(acp.methods.client.fs.readTextFile, {
        sessionId: this.sessionId,
        path: file,
        line: line ?? null,
        limit: limit ?? null,
      });
      return { content: response.content };
    } catch (error) {
      return { error: errorMessage(error) };
    }
  }

  /** 等待 ms 毫秒；期间收到取消时立即返回 false。 */
  sleep(ms: number): Promise<boolean> {
    return new Promise((resolve) => {
      if (this.signal.aborted) {
        resolve(false);
        return;
      }
      const onAbort = () => {
        clearTimeout(timer);
        resolve(false);
      };
      const timer = setTimeout(() => {
        this.signal.removeEventListener("abort", onAbort);
        resolve(true);
      }, ms);
      this.signal.addEventListener("abort", onAbort, { once: true });
    });
  }

  saveState(): void {
    this.session.state.updatedAt = new Date().toISOString();
    this.store.save(this.session.state);
  }
}

type Scenario = (turn: Turn, prompt: ParsedPrompt) => Promise<MockPromptResponse>;

const END_TURN: MockPromptResponse = { stopReason: "end_turn" };
const CANCELLED: MockPromptResponse = { stopReason: "cancelled" };

/** 把文本按 size 个 Unicode 码点切成片段。 */
export function chunk(text: string, size: number): string[] {
  const chars = Array.from(text);
  const pieces: string[] = [];
  for (let i = 0; i < chars.length; i += size) {
    pieces.push(chars.slice(i, i + size).join(""));
  }
  return pieces;
}

/** burst 场景第 i 个片段的文本：`[000]` … `[099]`。 */
export function burstChunk(index: number): string {
  return `[${String(index).padStart(3, "0")}]`;
}

interface GuardedAction {
  title: string;
  kind: acp.ToolKind;
  locations: acp.ToolCallLocation[];
  rawInput: unknown;
  /** 被允许后执行；返回是否成功、写进消息的说明和工具调用的内容。 */
  perform: () => Promise<{ ok: boolean; detail: string; content?: acp.ToolCallContent[] }>;
}

/**
 * 先发 tool_call，再申请审批：
 * - 回答 cancelled 或轮次已被取消：以 cancelled 结束；
 * - 拒绝：消息为 `<场景>: rejected (<optionId>)`；
 * - 允许：执行动作，消息为 `<场景>: allowed (<optionId>); <说明>`。
 */
async function guarded(turn: Turn, scenario: string, action: GuardedAction) {
  const toolCallId = `${scenario}-${randomUUID().slice(0, 8)}`;
  const { title, kind, locations, rawInput } = action;
  await turn.toolCall({ toolCallId, title, kind, status: "pending", locations, rawInput });
  const decision = await turn.ask({ toolCallId, title, kind, status: "pending", locations, rawInput });
  if (decision.outcome === "cancelled" || turn.signal.aborted) {
    return CANCELLED;
  }
  if (!decision.allowed) {
    await turn.toolUpdate({ toolCallId, status: "failed" });
    await turn.text(`${scenario}: rejected (${decision.optionId})`);
    return END_TURN;
  }
  await turn.toolUpdate({ toolCallId, status: "in_progress" });
  const result = await action.perform();
  await turn.toolUpdate({
    toolCallId,
    status: result.ok ? "completed" : "failed",
    ...(result.content ? { content: result.content } : {}),
  });
  await turn.text(`${scenario}: allowed (${decision.optionId}); ${result.detail}`);
  return END_TURN;
}

function editAction(turn: Turn, file: string): GuardedAction {
  return {
    title: `Edit ${file}`,
    kind: "edit",
    locations: [{ path: file }],
    rawInput: { path: file, content: EDIT_CONTENT },
    perform: async () => {
      const error = await turn.writeFile(file, EDIT_CONTENT);
      return error
        ? { ok: false, detail: `write failed: ${error}` }
        : {
            ok: true,
            detail: `wrote ${file}`,
            content: [{ type: "diff", path: file, oldText: null, newText: EDIT_CONTENT }],
          };
    },
  };
}

export const SCENARIOS: Readonly<Record<string, Scenario>> = {
  /** 把正文按 8 个字符切片回显，报告用量，以 end_turn 结束。 */
  async echo(turn, prompt) {
    for (const piece of chunk(prompt.body, ECHO_CHUNK)) {
      await turn.text(piece);
    }
    const inputTokens = Array.from(prompt.text).length;
    const outputTokens = Array.from(prompt.body).length;
    const usage = { inputTokens, outputTokens, totalTokens: inputTokens + outputTokens };
    turn.session.state.usedTokens += usage.totalTokens;
    turn.saveState();
    await turn.send({
      sessionUpdate: "usage_update",
      used: turn.session.state.usedTokens,
      size: CONTEXT_SIZE,
    });
    return { stopReason: "end_turn", usage };
  },

  async think(turn) {
    await turn.thought("Let me think ");
    await turn.thought("about this.");
    await turn.text("Here is ");
    await turn.text("my answer.");
    return END_TURN;
  },

  /** read 类工具调用 → tool_call_update(completed) → plan → 消息。 */
  async tools(turn) {
    const file = path.join(turn.cwd, "mock.txt");
    const toolCallId = `tools-${randomUUID().slice(0, 8)}`;
    await turn.toolCall({
      toolCallId,
      title: "Read mock.txt",
      kind: "read",
      status: "in_progress",
      locations: [{ path: file }],
      rawInput: { path: file },
    });
    await turn.toolUpdate({
      toolCallId,
      status: "completed",
      content: [{ type: "content", content: { type: "text", text: "mock file contents" } }],
    });
    await turn.plan([
      { content: "Read mock.txt", priority: "high", status: "completed" },
      { content: "Summarize the file", priority: "medium", status: "in_progress" },
      { content: "Report back", priority: "low", status: "pending" },
    ]);
    await turn.text("tools: read mock.txt");
    return END_TURN;
  },

  /** 申请编辑 `<cwd>/mock.txt`，允许后经 fs/write_text_file 写入。 */
  "edit-in": (turn) => guarded(turn, "edit-in", editAction(turn, path.join(turn.cwd, "mock.txt"))),

  /** 申请编辑工作区外的 /tmp/snw-mock-outside.txt，允许后经 fs/write_text_file 写入。 */
  "edit-out": (turn) => guarded(turn, "edit-out", editAction(turn, OUTSIDE_FILE)),

  /** 申请 execute；允许后只模拟执行，不真的运行命令。 */
  exec: (turn) =>
    guarded(turn, "exec", {
      title: "Run echo snw-mock",
      kind: "execute",
      locations: [{ path: turn.cwd }],
      rawInput: { command: "echo snw-mock", cwd: turn.cwd },
      perform: async () => ({
        ok: true,
        detail: "ran echo snw-mock (simulated)",
        content: [{ type: "content", content: { type: "text", text: "snw-mock\n" } }],
      }),
    }),

  /** 申请 fetch；允许后只模拟，不访问网络。 */
  fetch: (turn) =>
    guarded(turn, "fetch", {
      title: "Fetch https://example.com/",
      kind: "fetch",
      locations: [],
      rawInput: { url: "https://example.com/" },
      perform: async () => ({ ok: true, detail: "fetched https://example.com/ (simulated)" }),
    }),

  /** 申请 switch_mode 切到 acceptEdits；允许后切换模式并发 current_mode_update。 */
  switch: (turn) =>
    guarded(turn, "switch", {
      title: "Switch mode to acceptEdits",
      kind: "switch_mode",
      locations: [],
      rawInput: { modeId: "acceptEdits" },
      perform: async () => {
        turn.session.state.modeId = "acceptEdits";
        turn.saveState();
        await turn.send({ sessionUpdate: "current_mode_update", currentModeId: "acceptEdits" });
        return { ok: true, detail: "mode acceptEdits" };
      },
    }),

  /** 不经审批，直接经 fs/write_text_file 写 `<cwd>/mock-direct.txt`。 */
  async "fs-direct"(turn) {
    const file = path.join(turn.cwd, "mock-direct.txt");
    const error = await turn.writeFile(file, DIRECT_CONTENT);
    await turn.text(error ? `fs-direct: write failed: ${error}` : `fs-direct: wrote ${file}`);
    return END_TURN;
  },

  /** 计划场景表之外的补充场景：经 fs/read_text_file 读 `<cwd>/mock.txt`，参数为可选的 line 和 limit。 */
  async "fs-read"(turn, prompt) {
    const file = path.join(turn.cwd, "mock.txt");
    const [line, limit] = prompt.args.map((arg) => Number.parseInt(arg, 10));
    const result = await turn.readFile(file, validNumber(line), validNumber(limit));
    await turn.text("error" in result ? `fs-read: read failed: ${result.error}` : `fs-read: ${result.content}`);
    return END_TURN;
  },

  /** 输出收到的环境变量名，按字典序每行一个，不输出取值。 */
  async env(turn) {
    const names = Object.keys(process.env)
      .filter((name) => !SELF_INJECTED_ENV.has(name))
      .sort();
    await turn.text(names.length > 0 ? names.join("\n") : "(none)");
    return END_TURN;
  },

  /** 每 100 毫秒发一个片段 `tick <n>\n`，共 30 秒（参数可改，单位毫秒）；取消后立即以 cancelled 结束。 */
  async slow(turn, prompt) {
    const duration = validNumber(Number.parseInt(prompt.args[0] ?? "", 10)) ?? SLOW_DEFAULT_MS;
    const start = Date.now();
    for (let tick = 0; ; tick++) {
      if (turn.signal.aborted) return CANCELLED;
      await turn.text(`tick ${tick}\n`);
      const remaining = duration - (Date.now() - start);
      if (remaining <= 0) return END_TURN;
      if (!(await turn.sleep(Math.min(SLOW_INTERVAL_MS, remaining)))) return CANCELLED;
    }
  },

  /** 不等待地连发 100 个片段 `[000]`…`[099]`。 */
  async burst(turn) {
    await turn.sendAll(
      Array.from({ length: BURST_COUNT }, (_, index) => ({
        sessionUpdate: "agent_message_chunk" as const,
        content: { type: "text" as const, text: burstChunk(index) },
      })),
    );
    return END_TURN;
  },

  /** 发一个片段后在 stderr 写一行说明，以退出码 3 退出，不回复 prompt。 */
  async crash(turn) {
    await turn.text("crash: exiting mid-turn");
    writeSync(2, "snw-mock-agent: crash scenario, exiting mid-turn\n");
    process.exit(CRASH_EXIT_CODE);
  },

  /** 对 prompt 回复 JSON-RPC 错误 -32603。 */
  async error() {
    throw acp.RequestError.internalError({ scenario: "error" }, "snw-mock-agent error scenario");
  },
};

/**
 * 运行指令选中的场景；未知场景回复 -32602，data 里列出全部场景。
 * 轮次中途收到 session/cancel 的，不论场景是否已做完，都以 cancelled 结束。
 */
export async function runScenario(turn: Turn, prompt: ParsedPrompt): Promise<MockPromptResponse> {
  const scenario = SCENARIOS[prompt.scenario];
  if (!scenario) {
    throw acp.RequestError.invalidParams(
      { scenario: prompt.scenario, known: Object.keys(SCENARIOS) },
      `unknown scenario ${JSON.stringify(prompt.scenario)}`,
    );
  }
  turn.remember({ sessionUpdate: "user_message_chunk", content: { type: "text", text: prompt.text } });
  const response = await scenario(turn, prompt);
  return turn.signal.aborted ? CANCELLED : response;
}

function validNumber(value: number | undefined): number | undefined {
  return value !== undefined && Number.isFinite(value) && value >= 0 ? value : undefined;
}

function errorMessage(error: unknown): string {
  return error instanceof Error ? error.message : String(error);
}

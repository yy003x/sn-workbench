/**
 * mock 的状态目录（`SNW_MOCK_STATE_DIR`，默认 `<系统临时目录>/snw-mock-agent`）：
 *
 *   calls.jsonl                      客户端发来的每个请求和通知，一行一条：
 *                                    {"time","pid","method","params"[,"result"|"error"]}
 *                                    请求在回复时写入并带上 result 或 error；通知收到即写入
 *   sessions/<sessionId>.json        会话状态：cwd、模式、配置项、累计用量
 *   sessions/<sessionId>.history.jsonl  会话历史（每行一个 SessionUpdate），session/load 时回放
 *
 * 全部用同步写：会话状态先写临时文件再 rename，历史和调用记录用追加写，
 * 进程在任意时刻崩溃，新进程都能读到崩溃前已发出的内容。
 */
import { appendFileSync, mkdirSync, readFileSync, renameSync, writeFileSync } from "node:fs";
import path from "node:path";
import type { acp } from "@snw/agent-kit";
import type { ConfigValues } from "./options.js";

export interface SessionState {
  sessionId: string;
  cwd: string;
  modeId: string;
  config: ConfigValues;
  /** echo 场景累计报告的 token 数，用作 usage_update 的 used。 */
  usedTokens: number;
  createdAt: string;
  updatedAt: string;
}

export interface CallRecord {
  time: string;
  pid: number;
  method: string;
  params: unknown;
  result?: unknown;
  error?: unknown;
}

const SAFE_ID = /^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/;

export class StateStore {
  constructor(readonly dir: string) {}

  save(state: SessionState): void {
    const file = this.sessionFile(state.sessionId);
    this.ensureSessionsDir();
    const temp = `${file}.${process.pid}.tmp`;
    writeFileSync(temp, `${JSON.stringify(state, null, 2)}\n`);
    renameSync(temp, file);
  }

  /** 读取会话状态；不存在或 id 不合法时返回 undefined。 */
  read(sessionId: string): SessionState | undefined {
    if (!SAFE_ID.test(sessionId)) return undefined;
    try {
      return JSON.parse(readFileSync(this.sessionFile(sessionId), "utf8")) as SessionState;
    } catch {
      return undefined;
    }
  }

  appendHistory(sessionId: string, updates: readonly acp.SessionUpdate[]): void {
    if (updates.length === 0) return;
    this.ensureSessionsDir();
    const lines = updates.map((update) => `${JSON.stringify(update)}\n`).join("");
    appendFileSync(this.historyFile(sessionId), lines);
  }

  /** 读取会话历史；崩溃时写了一半的行会被跳过。 */
  readHistory(sessionId: string): acp.SessionUpdate[] {
    let text: string;
    try {
      text = readFileSync(this.historyFile(sessionId), "utf8");
    } catch {
      return [];
    }
    const history: acp.SessionUpdate[] = [];
    for (const line of text.split("\n")) {
      if (!line.trim()) continue;
      try {
        history.push(JSON.parse(line) as acp.SessionUpdate);
      } catch {
        // 跳过不完整的行。
      }
    }
    return history;
  }

  recordCall(record: CallRecord): void {
    mkdirSync(this.dir, { recursive: true });
    appendFileSync(path.join(this.dir, "calls.jsonl"), `${JSON.stringify(record)}\n`);
  }

  private sessionFile(sessionId: string): string {
    return path.join(this.dir, "sessions", `${checkId(sessionId)}.json`);
  }

  private historyFile(sessionId: string): string {
    return path.join(this.dir, "sessions", `${checkId(sessionId)}.history.jsonl`);
  }

  private ensureSessionsDir(): void {
    mkdirSync(path.join(this.dir, "sessions"), { recursive: true });
  }
}

function checkId(sessionId: string): string {
  if (!SAFE_ID.test(sessionId)) {
    throw new Error(`unsafe session id ${JSON.stringify(sessionId)}`);
  }
  return sessionId;
}

/**
 * 从连接旁路记录客户端发来的消息：请求等到回复时连同 result 或 error 一起写入，
 * 通知收到即写入。agent 自己发出的请求和收到的回复不记录。
 */
export class CallRecorder {
  private readonly pending = new Map<string, { method: string; params: unknown }>();

  constructor(private readonly store: StateStore) {}

  readonly onIncoming = (message: acp.AnyMessage): void => {
    if (!("method" in message)) return;
    if ("id" in message) {
      this.pending.set(JSON.stringify(message.id), {
        method: message.method,
        params: message.params,
      });
      return;
    }
    this.write({ method: message.method, params: message.params });
  };

  readonly onOutgoing = (message: acp.AnyMessage): void => {
    if ("method" in message) return;
    const key = JSON.stringify(message.id);
    const request = this.pending.get(key);
    if (!request) return;
    this.pending.delete(key);
    this.write(
      "result" in message
        ? { ...request, result: message.result }
        : { ...request, error: message.error },
    );
  };

  private write(entry: Pick<CallRecord, "method" | "params" | "result" | "error">): void {
    try {
      this.store.recordCall({ time: new Date().toISOString(), pid: process.pid, ...entry });
    } catch {
      // 记录失败不影响协议本身。
    }
  }
}

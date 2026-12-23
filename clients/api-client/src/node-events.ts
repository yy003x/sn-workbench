/**
 * Node 版的事件订阅：用 fetch 读取事件流，用 `EventSourceParserStream` 解析。
 * 断线后带 `Last-Event-ID` 重连，退避时间从 0.5 秒逐步增加到 5 秒；收到 `end` 事件后停止。
 */
import { EventSourceParserStream } from "eventsource-parser/stream";
import type { FetchLike } from "./client.js";
import { ApiError, isAbortError } from "./errors.js";
import { eventsUrl, STREAM_END, STREAM_PING, type EventsUrlOptions } from "./events.js";
import type { Event } from "./types.js";

export interface NodeSubscribeOptions extends EventsUrlOptions {
  baseUrl: string;
  sessionId: string;
  /** 走 Unix socket 或 TCP 的 fetch（见 `connect`）。 */
  fetch: FetchLike;
  /** 每次请求都带上的请求头，例如 `Authorization`。 */
  headers?: Record<string, string>;
  onEvent(event: Event): void;
  /** 收到 `end`：data 为 `{session, turn}`。 */
  onEnd?(data: unknown): void;
  /** 每次连接建立（包括重连）。 */
  onOpen?(): void;
  /** 连接出错：fatal 为 false 时会按退避时间重连。 */
  onError?(info: { fatal: boolean; error: unknown }): void;
  /** 第一次重连前的等待，默认 500 毫秒；之后每次翻倍。 */
  minBackoffMs?: number;
  /** 重连等待的上限，默认 5000 毫秒。 */
  maxBackoffMs?: number;
  /** 多久没收到任何数据（包括 15 秒一次的 ping）就断开重连，默认 45 秒。 */
  idleTimeoutMs?: number;
  signal?: AbortSignal;
}

export type StreamResult =
  | { reason: "end"; data: unknown }
  | { reason: "closed" }
  | { reason: "error"; error: unknown };

export interface NodeEventSubscription {
  /** 已收到的最大 seq，也是下次重连的 Last-Event-ID。 */
  readonly lastSeq: number;
  /** 订阅结束（收到 end、调用 close 或遇到不可恢复的错误）时完成，不会 reject。 */
  readonly done: Promise<StreamResult>;
  close(): void;
}

/** 这些状态码重连也不会成功，直接结束订阅。 */
const FATAL_STATUSES = new Set([400, 401, 403, 404, 405, 406, 410, 415, 422]);

export function streamSessionEvents(options: NodeSubscribeOptions): NodeEventSubscription {
  const minBackoff = options.minBackoffMs ?? 500;
  const maxBackoff = options.maxBackoffMs ?? 5000;
  const idleTimeout = options.idleTimeoutMs ?? 45_000;
  const stop = new AbortController();
  let lastSeq = options.after ?? 0;
  let closed = false;

  const close = () => {
    if (closed) return;
    closed = true;
    stop.abort();
  };
  if (options.signal) {
    if (options.signal.aborted) close();
    else options.signal.addEventListener("abort", close, { once: true });
  }

  const run = async (): Promise<StreamResult> => {
    let delay = minBackoff;
    while (!closed) {
      const attempt = new AbortController();
      const abortAttempt = () => attempt.abort();
      stop.signal.addEventListener("abort", abortAttempt);
      let idleTimer: ReturnType<typeof setTimeout> | undefined;
      const touch = () => {
        clearTimeout(idleTimer);
        idleTimer = setTimeout(() => attempt.abort(new Error(`${idleTimeout} 毫秒没有收到数据`)), idleTimeout);
      };
      let received = false;
      try {
        const headers = new Headers({ Accept: "text/event-stream", ...options.headers });
        if (lastSeq > 0) headers.set("Last-Event-ID", String(lastSeq));
        const url = eventsUrl(options.baseUrl, options.sessionId, { after: lastSeq, turn: options.turn });
        touch();
        const response = await options.fetch(new Request(url, { headers, signal: attempt.signal }));
        if (!response.ok) {
          const error = ApiError.fromResponse(response, await readBody(response));
          if (FATAL_STATUSES.has(response.status)) {
            options.onError?.({ fatal: true, error });
            return { reason: "error", error };
          }
          throw error;
        }
        if (!response.body) throw new Error("事件流响应没有内容");
        options.onOpen?.();
        const reader = response.body
          .pipeThrough(new TextDecoderStream())
          .pipeThrough(new EventSourceParserStream())
          .getReader();
        try {
          for (;;) {
            const { value, done } = await reader.read();
            if (done) break;
            touch();
            received = true;
            if (value.event === STREAM_PING) continue;
            const data = parseJSON(value.data);
            if (value.event === STREAM_END) {
              closed = true;
              options.onEnd?.(data);
              return { reason: "end", data };
            }
            const event = data as Event | null;
            if (!event || typeof event !== "object") continue;
            if (typeof event.seq === "number") {
              if (event.seq <= lastSeq) continue;
              lastSeq = event.seq;
            }
            try {
              options.onEvent(event);
            } catch (error) {
              // 处理函数自身的错误不重试：重连只会在同一个位置再次失败
              closed = true;
              options.onError?.({ fatal: true, error });
              return { reason: "error", error };
            }
          }
        } finally {
          reader.cancel().catch(() => {});
        }
        if (!closed) options.onError?.({ fatal: false, error: new Error("事件流被服务端关闭") });
      } catch (error) {
        if (closed) break;
        options.onError?.({ fatal: false, error: isAbortError(error) ? (attempt.signal.reason ?? error) : error });
      } finally {
        clearTimeout(idleTimer);
        stop.signal.removeEventListener("abort", abortAttempt);
      }
      if (closed) break;
      if (received) delay = minBackoff;
      await sleep(delay, stop.signal);
      delay = Math.min(delay * 2, maxBackoff);
    }
    return { reason: "closed" };
  };

  const done = run().catch((error: unknown): StreamResult => ({ reason: "error", error }));
  return {
    get lastSeq() {
      return lastSeq;
    },
    done,
    close,
  };
}

async function readBody(response: Response): Promise<unknown> {
  try {
    const text = await response.text();
    try {
      return JSON.parse(text);
    } catch {
      return text;
    }
  } catch {
    return undefined;
  }
}

function parseJSON(data: string): unknown {
  try {
    return JSON.parse(data);
  } catch {
    return null;
  }
}

function sleep(ms: number, signal: AbortSignal): Promise<void> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve();
      return;
    }
    const timer = setTimeout(() => {
      signal.removeEventListener("abort", onAbort);
      resolve();
    }, ms);
    const onAbort = () => {
      clearTimeout(timer);
      resolve();
    };
    signal.addEventListener("abort", onAbort, { once: true });
  });
}

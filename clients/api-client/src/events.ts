/**
 * 浏览器版的事件订阅：原生 `EventSource`，同源请求自动带 cookie，断线后浏览器会带着
 * `Last-Event-ID` 自动重连。服务层的每个事件都有名字（`event: <type>`），所以要逐个类型监听。
 */
import { EVENT_TYPES, type Event } from "./types.js";

export interface EventsUrlOptions {
  /** 从这个 seq 之后开始补发；浏览器重连时的 Last-Event-ID 优先于它。 */
  after?: number;
  /** 只订阅一个轮次：该轮结束后服务层发 `end` 事件。 */
  turn?: string;
}

/** 会话事件流的地址：`<baseUrl>/api/sessions/<id>/events?after=&turn=`。 */
export function eventsUrl(baseUrl: string, sessionId: string, options: EventsUrlOptions = {}): string {
  const query = new URLSearchParams();
  if (options.after !== undefined && options.after > 0) query.set("after", String(options.after));
  if (options.turn) query.set("turn", options.turn);
  const qs = query.toString();
  return `${baseUrl.replace(/\/+$/, "")}/api/sessions/${encodeURIComponent(sessionId)}/events${qs ? `?${qs}` : ""}`;
}

export interface EventSubscriptionHandlers {
  /** 收到一条事件（已按 seq 去重）。 */
  onEvent(event: Event): void;
  /** 单轮订阅收到 `end`：data 为 `{session, turn}`。之后订阅自动关闭。 */
  onEnd?(data: unknown): void;
  /** 连接建立（包括重连成功）。 */
  onOpen?(): void;
  /**
   * 连接出错。`fatal` 为 false 表示浏览器正在自动重连；为 true 表示连接已关闭、不会再重连
   * （例如服务返回 401 或 404），调用方可以自行决定是否重新订阅。
   */
  onError?(info: { fatal: boolean }): void;
}

export interface BrowserSubscribeOptions extends EventsUrlOptions, EventSubscriptionHandlers {
  /** 服务地址，默认同源（空字符串）。 */
  baseUrl?: string;
  sessionId: string;
  /** 测试时注入的 EventSource 实现。 */
  EventSource?: typeof EventSource;
}

export interface EventSubscription {
  /** 已收到的最大 seq。 */
  readonly lastSeq: number;
  close(): void;
}

/** SSE 里除服务层事件以外的两个控制事件。 */
export const STREAM_END = "end";
export const STREAM_PING = "ping";

export function subscribeSessionEvents(options: BrowserSubscribeOptions): EventSubscription {
  const Impl = options.EventSource ?? globalThis.EventSource;
  if (!Impl) throw new Error("当前环境没有 EventSource");
  let lastSeq = options.after ?? 0;
  let closed = false;
  const source = new Impl(eventsUrl(options.baseUrl ?? "", options.sessionId, options));

  const close = () => {
    if (closed) return;
    closed = true;
    source.close();
  };

  const onMessage = (message: MessageEvent<string>) => {
    if (closed) return;
    let event: Event;
    try {
      event = JSON.parse(message.data) as Event;
    } catch {
      return;
    }
    if (typeof event.seq === "number") {
      if (event.seq <= lastSeq) return;
      lastSeq = event.seq;
    }
    options.onEvent(event);
  };

  for (const type of EVENT_TYPES) {
    if (type === "error") continue;
    source.addEventListener(type, onMessage as (e: globalThis.Event) => void);
  }
  // 服务层的 error 事件和 EventSource 自己的连接错误共用 "error" 这个名字：有 data 的是服务层事件
  source.addEventListener("error", (e: globalThis.Event) => {
    if (closed) return;
    if (typeof (e as MessageEvent).data === "string") {
      onMessage(e as MessageEvent<string>);
      return;
    }
    const fatal = source.readyState === Impl.CLOSED;
    if (fatal) closed = true;
    options.onError?.({ fatal });
  });
  source.addEventListener(STREAM_END, (e: globalThis.Event) => {
    if (closed) return;
    let data: unknown = null;
    try {
      data = JSON.parse((e as MessageEvent<string>).data);
    } catch {
      // 忽略无法解析的 data
    }
    close();
    options.onEnd?.(data);
  });
  source.addEventListener("open", () => {
    if (!closed) options.onOpen?.();
  });

  return {
    get lastSeq() {
      return lastSeq;
    },
    close,
  };
}

/** TUI 用到的数据 hook：轮询、当前时间、会话时间线（详情 + 事件流）。 */
import { useEffect, useRef, useState } from "react";
import {
  applyEvents,
  emptyTimeline,
  isAbortError,
  seedTimeline,
  type Event,
  type Session,
  type Timeline,
} from "@snw/api-client";
import type { NodeEventSubscription } from "@snw/api-client/node";
import { describeError } from "../lib/format.js";
import type { ServiceClient, SubscribeFn } from "../lib/io.js";

/** 立即执行一次 load，之后每隔 intervalMs 再执行；deps 变化或卸载时停止。 */
export function usePolling(load: (signal: AbortSignal) => Promise<void>, intervalMs: number, deps: readonly unknown[]): void {
  const loadRef = useRef(load);
  loadRef.current = load;
  useEffect(() => {
    const controller = new AbortController();
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = async () => {
      try {
        await loadRef.current(controller.signal);
      } catch {
        // load 自己处理错误
      }
      if (!controller.signal.aborted) timer = setTimeout(() => void tick(), intervalMs);
    };
    void tick();
    return () => {
      controller.abort();
      clearTimeout(timer);
    };
  }, [intervalMs, ...deps]);
}

/** 每隔 intervalMs 返回一次当前时间（用于倒计时和相对时间）；active 为 false 时不计时。 */
export function useNow(intervalMs: number, active = true): number {
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (!active) return;
    setNow(Date.now());
    const timer = setInterval(() => setNow(Date.now()), intervalMs);
    return () => clearInterval(timer);
  }, [intervalMs, active]);
  return now;
}

export interface SessionTimelineState {
  session: Session | null;
  timeline: Timeline | null;
  /** 加载或事件流出错的说明。 */
  error: string | null;
  /** 事件流已连接。 */
  connected: boolean;
}

/** 合并这么多毫秒内到达的事件再渲染，流式输出时不会每个片段都重绘。 */
const BATCH_MS = 30;

/**
 * 会话的时间线：先用会话详情预置（轮次、待审批项），再订阅事件流、从头回放并接收实时事件
 * （和网页共用 api-client 的时间线逻辑）。断线时由 api-client 带 Last-Event-ID 续传。
 */
export function useSessionTimeline(id: string, client: ServiceClient, subscribe: SubscribeFn): SessionTimelineState {
  const [state, setState] = useState<SessionTimelineState>({ session: null, timeline: null, error: null, connected: false });

  useEffect(() => {
    let stopped = false;
    let subscription: NodeEventSubscription | null = null;
    let queue: Event[] = [];
    let timer: ReturnType<typeof setTimeout> | undefined;
    const controller = new AbortController();
    setState({ session: null, timeline: null, error: null, connected: false });

    const flush = () => {
      timer = undefined;
      const batch = queue;
      queue = [];
      if (stopped || batch.length === 0) return;
      setState((prev) => {
        let session = prev.session;
        for (const event of batch) {
          if ((event.type === "session.status" || event.type === "session.created") && isSession(event.data, id)) {
            // 从头回放时，旧快照不能覆盖刚读到的权限档和模型。
            if (!session || Date.parse(event.data.updated_at) >= Date.parse(session.updated_at)) session = event.data;
          }
        }
        return { ...prev, session, timeline: applyEvents(prev.timeline ?? emptyTimeline(), batch) };
      });
    };

    void (async () => {
      try {
        const detail = await client.getSession(id, { signal: controller.signal });
        if (stopped) return;
        setState({ session: detail.session, timeline: seedTimeline(detail), error: null, connected: false });
        subscription = subscribe(id, {
          after: 0,
          onOpen: () => {
            if (!stopped) setState((prev) => ({ ...prev, connected: true, error: null }));
          },
          onError: ({ fatal, error }) => {
            if (stopped) return;
            setState((prev) => ({ ...prev, connected: false, error: fatal ? `事件流已断开：${describeError(error)}` : prev.error }));
          },
          onEvent: (event) => {
            queue.push(event);
            timer ??= setTimeout(flush, BATCH_MS);
          },
        });
      } catch (error) {
        if (!stopped && !isAbortError(error)) setState((prev) => ({ ...prev, error: describeError(error) }));
      }
    })();

    return () => {
      stopped = true;
      controller.abort();
      subscription?.close();
      clearTimeout(timer);
    };
  }, [id, client, subscribe]);

  return state;
}

function isSession(value: unknown, id: string): value is Session {
  return typeof value === "object" && value !== null && (value as Session).id === id && typeof (value as Session).status === "string";
}

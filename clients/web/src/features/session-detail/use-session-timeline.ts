import { useQueryClient } from "@tanstack/react-query";
import { useEffect, useRef, useState } from "react";
import {
  applyEvents,
  seedTimeline,
  subscribeSessionEvents,
  type Event,
  type EventSubscription,
  type SessionDetail,
  type Timeline,
} from "@snw/api-client";
import { queryKeys } from "@/lib/api";

export type StreamState = "connecting" | "open" | "reconnecting";

/** 这些事件会改变会话或轮次的状态：收到后刷新会话详情和列表。 */
const REFRESH_TYPES = new Set([
  "session.created",
  "session.status",
  "turn.queued",
  "turn.started",
  "turn.finished",
  "permission.requested",
  "permission.resolved",
]);

const nextFrame: (callback: () => void) => number =
  typeof requestAnimationFrame === "function" ? requestAnimationFrame : (callback) => window.setTimeout(callback, 16);
const cancelFrame: (handle: number) => void =
  typeof cancelAnimationFrame === "function" ? cancelAnimationFrame : (handle) => window.clearTimeout(handle);

/**
 * 会话的时间线：先用会话详情预置（轮次、待审批项），再用 EventSource 从头回放事件并接收实时事件。
 * 事件按动画帧合批，流式输出时每帧最多渲染一次。浏览器断线后会带 Last-Event-ID 自动重连；
 * 服务返回错误（例如 401）导致连接关闭时，按退避时间从已收到的位置重新订阅。
 */
export function useSessionTimeline(
  sessionId: string,
  detail: SessionDetail | undefined,
  options: { EventSource?: typeof EventSource } = {},
): { timeline: Timeline | null; stream: StreamState } {
  const queryClient = useQueryClient();
  const [state, setState] = useState<{ sessionId: string; timeline: Timeline | null }>({ sessionId, timeline: null });
  const [stream, setStream] = useState<StreamState>("connecting");
  const detailRef = useRef(detail);
  detailRef.current = detail;
  const ready = detail !== undefined && detail.session.id === sessionId;
  const EventSourceImpl = options.EventSource;

  useEffect(() => {
    if (!ready) return;
    const seed = seedTimeline(detailRef.current!);
    setState({ sessionId, timeline: seed });
    setStream("connecting");

    let queue: Event[] = [];
    let frame = 0;
    let refreshTimer: ReturnType<typeof setTimeout> | undefined;
    let retryTimer: ReturnType<typeof setTimeout> | undefined;
    let backoff = 1000;
    let subscription: EventSubscription | null = null;
    let stopped = false;

    const flush = () => {
      frame = 0;
      const batch = queue;
      queue = [];
      setState((prev) => ({ sessionId, timeline: applyEvents(prev.sessionId === sessionId && prev.timeline ? prev.timeline : seed, batch) }));
    };

    const refresh = () => {
      if (refreshTimer) return;
      refreshTimer = setTimeout(() => {
        refreshTimer = undefined;
        void queryClient.invalidateQueries({ queryKey: queryKeys.session(sessionId) });
        void queryClient.invalidateQueries({ queryKey: queryKeys.sessions });
      }, 250);
    };

    const connect = (after: number) => {
      if (stopped) return;
      subscription = subscribeSessionEvents({
        sessionId,
        after,
        EventSource: EventSourceImpl,
        onOpen: () => {
          backoff = 1000;
          setStream("open");
        },
        onEvent: (event) => {
          queue.push(event);
          if (!frame) frame = nextFrame(flush);
          if (REFRESH_TYPES.has(event.type)) refresh();
        },
        onError: ({ fatal }) => {
          setStream("reconnecting");
          if (!fatal) return;
          // 连接被关闭（例如 401、服务重启）：刷新详情（401 会切到登录提示页），再从已收到的位置重新订阅
          const last = subscription?.lastSeq ?? after;
          subscription?.close();
          void queryClient.invalidateQueries({ queryKey: queryKeys.session(sessionId) });
          retryTimer = setTimeout(() => connect(last), backoff);
          backoff = Math.min(backoff * 2, 10_000);
        },
      });
    };
    connect(0);

    return () => {
      stopped = true;
      subscription?.close();
      if (frame) cancelFrame(frame);
      clearTimeout(refreshTimer);
      clearTimeout(retryTimer);
    };
  }, [sessionId, ready, queryClient, EventSourceImpl]);

  return { timeline: state.sessionId === sessionId ? state.timeline : null, stream };
}

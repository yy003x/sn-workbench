import { describe, expect, it } from "vitest";
import { eventsUrl, subscribeSessionEvents } from "./events.js";
import type { Event } from "./types.js";

/** 足够模拟浏览器行为的 EventSource：记录监听器，由测试主动派发事件。 */
class FakeEventSource {
  static readonly CONNECTING = 0;
  static readonly OPEN = 1;
  static readonly CLOSED = 2;
  static instances: FakeEventSource[] = [];

  readonly url: string;
  readyState = FakeEventSource.CONNECTING;
  private listeners = new Map<string, ((e: unknown) => void)[]>();

  constructor(url: string) {
    this.url = url;
    FakeEventSource.instances.push(this);
  }

  addEventListener(type: string, listener: (e: unknown) => void) {
    this.listeners.set(type, [...(this.listeners.get(type) ?? []), listener]);
  }

  close() {
    this.readyState = FakeEventSource.CLOSED;
  }

  emit(type: string, init?: { data?: string }) {
    const event = init ? Object.assign(new globalThis.Event(type), { data: init.data }) : new globalThis.Event(type);
    for (const listener of this.listeners.get(type) ?? []) listener(event);
  }

  serverEvent(event: Event) {
    this.emit(event.type, { data: JSON.stringify(event) });
  }

  listenedTypes() {
    return [...this.listeners.keys()].sort();
  }
}

const makeEvent = (seq: number, type = "agent.update"): Event => ({
  seq,
  session_id: "ses_1",
  turn_id: "trn_1",
  type,
  data: { sessionUpdate: "agent_message_chunk", content: { type: "text", text: String(seq) } },
  created_at: "2026-12-23T00:00:00.000Z",
});

function subscribe(extra: Partial<Parameters<typeof subscribeSessionEvents>[0]> = {}) {
  FakeEventSource.instances = [];
  const received: Event[] = [];
  const errors: { fatal: boolean }[] = [];
  const ends: unknown[] = [];
  let opened = 0;
  const sub = subscribeSessionEvents({
    sessionId: "ses_1",
    EventSource: FakeEventSource as unknown as typeof EventSource,
    onEvent: (e) => received.push(e),
    onError: (info) => errors.push(info),
    onEnd: (data) => ends.push(data),
    onOpen: () => opened++,
    ...extra,
  });
  return { sub, source: FakeEventSource.instances[0]!, received, errors, ends, opened: () => opened };
}

describe("eventsUrl", () => {
  it("builds the session events url", () => {
    expect(eventsUrl("", "ses_1")).toBe("/api/sessions/ses_1/events");
    expect(eventsUrl("http://127.0.0.1:8790/", "ses 1", { after: 12, turn: "trn_2" })).toBe(
      "http://127.0.0.1:8790/api/sessions/ses%201/events?after=12&turn=trn_2",
    );
    expect(eventsUrl("", "s", { after: 0 })).toBe("/api/sessions/s/events");
  });
});

describe("subscribeSessionEvents (browser)", () => {
  it("listens to every service event type plus end and open", () => {
    const { source } = subscribe({ after: 5 });
    expect(source.url).toBe("/api/sessions/ses_1/events?after=5");
    expect(source.listenedTypes()).toEqual(
      [
        "agent.stderr",
        "agent.update",
        "end",
        "error",
        "open",
        "permission.requested",
        "permission.resolved",
        "session.created",
        "session.status",
        "turn.finished",
        "turn.queued",
        "turn.started",
      ].sort(),
    );
  });

  it("delivers events once, in order, and tracks lastSeq", () => {
    const { sub, source, received, opened } = subscribe({ after: 1 });
    source.emit("open");
    source.serverEvent(makeEvent(1)); // 已经有了
    source.serverEvent(makeEvent(2));
    source.serverEvent(makeEvent(3, "turn.started"));
    source.serverEvent(makeEvent(3)); // 重连后的重复
    expect(received.map((e) => e.seq)).toEqual([2, 3]);
    expect(sub.lastSeq).toBe(3);
    expect(opened()).toBe(1);
  });

  it("tells server error events apart from connection errors", () => {
    const { source, received, errors } = subscribe();
    source.serverEvent({ ...makeEvent(1, "error"), data: { code: "agent_error", message: "x" } });
    source.readyState = FakeEventSource.CONNECTING;
    source.emit("error");
    source.readyState = FakeEventSource.CLOSED;
    source.emit("error");
    expect(received.map((e) => e.type)).toEqual(["error"]);
    expect(errors).toEqual([{ fatal: false }, { fatal: true }]);
  });

  it("closes on end and stops delivering", () => {
    const { source, received, ends } = subscribe({ turn: "trn_1" });
    expect(source.url).toBe("/api/sessions/ses_1/events?turn=trn_1");
    source.serverEvent(makeEvent(1));
    source.emit("end", { data: JSON.stringify({ session: { id: "ses_1" }, turn: { id: "trn_1" } }) });
    source.serverEvent(makeEvent(2));
    expect(received.map((e) => e.seq)).toEqual([1]);
    expect(ends).toEqual([{ session: { id: "ses_1" }, turn: { id: "trn_1" } }]);
    expect(source.readyState).toBe(FakeEventSource.CLOSED);
  });

  it("close() stops the stream", () => {
    const { sub, source, received } = subscribe();
    sub.close();
    source.serverEvent(makeEvent(1));
    expect(received).toEqual([]);
    expect(source.readyState).toBe(FakeEventSource.CLOSED);
  });
});

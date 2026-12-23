import http from "node:http";
import type { AddressInfo } from "node:net";
import { Agent } from "undici";
import { afterEach, describe, expect, it } from "vitest";
import { ApiError } from "./errors.js";
import { createUndiciFetch } from "./node.js";
import { streamSessionEvents, type StreamResult } from "./node-events.js";
import type { Event } from "./types.js";

type Handler = (req: http.IncomingMessage, res: http.ServerResponse, attempt: number) => void;

interface TestServer {
  url: string;
  requests: { url: string; lastEventId: string | undefined; accept: string | undefined; at: number }[];
  close(): Promise<void>;
}

const servers: TestServer[] = [];
const agents: Agent[] = [];

afterEach(async () => {
  await Promise.all(servers.splice(0).map((s) => s.close()));
  await Promise.all(agents.splice(0).map((a) => a.close()));
});

async function serve(handler: Handler): Promise<TestServer> {
  const requests: TestServer["requests"] = [];
  const sockets = new Set<import("node:net").Socket>();
  const server = http.createServer((req, res) => {
    requests.push({
      url: req.url ?? "",
      lastEventId: req.headers["last-event-id"] as string | undefined,
      accept: req.headers.accept,
      at: Date.now(),
    });
    handler(req, res, requests.length);
  });
  server.on("connection", (socket) => {
    sockets.add(socket);
    socket.on("close", () => sockets.delete(socket));
  });
  await new Promise<void>((resolve) => server.listen(0, "127.0.0.1", resolve));
  const { port } = server.address() as AddressInfo;
  const s: TestServer = {
    url: `http://127.0.0.1:${port}`,
    requests,
    close: () =>
      new Promise((resolve) => {
        for (const socket of sockets) socket.destroy();
        server.close(() => resolve());
      }),
  };
  servers.push(s);
  return s;
}

function sseHead(res: http.ServerResponse) {
  res.writeHead(200, { "Content-Type": "text/event-stream", "Cache-Control": "no-cache" });
  res.flushHeaders();
}

function sendEvent(res: http.ServerResponse, seq: number, type = "agent.update") {
  const event: Event = {
    seq,
    session_id: "ses_1",
    turn_id: "trn_1",
    type,
    data: { sessionUpdate: "agent_message_chunk", content: { type: "text", text: `chunk ${seq}` } },
    created_at: "2026-12-23T00:00:00.000Z",
  };
  res.write(`id: ${seq}\nevent: ${type}\ndata: ${JSON.stringify(event)}\n\n`);
}

function fetcher() {
  const agent = new Agent();
  agents.push(agent);
  return createUndiciFetch(agent);
}

describe("streamSessionEvents (Node)", () => {
  it("parses events, skips pings and stops on end", async () => {
    const server = await serve((_req, res) => {
      sseHead(res);
      res.write("event: ping\ndata: {}\n\n");
      sendEvent(res, 1, "turn.started");
      sendEvent(res, 2);
      // 一个事件分两次写出，验证跨数据块的解析
      const third = `id: 3\nevent: agent.update\ndata: ${JSON.stringify({ seq: 3, session_id: "ses_1", turn_id: "trn_1", type: "agent.update", data: {}, created_at: "" })}\n\n`;
      res.write(third.slice(0, 20));
      setTimeout(() => {
        res.write(third.slice(20));
        res.write(`event: end\ndata: ${JSON.stringify({ session: { id: "ses_1" }, turn: { id: "trn_1", status: "succeeded" } })}\n\n`);
      }, 20);
    });
    const received: Event[] = [];
    const ends: unknown[] = [];
    const sub = streamSessionEvents({
      baseUrl: server.url,
      sessionId: "ses_1",
      turn: "trn_1",
      fetch: fetcher(),
      onEvent: (e) => received.push(e),
      onEnd: (d) => ends.push(d),
    });
    const result = await sub.done;
    expect(result).toEqual({ reason: "end", data: { session: { id: "ses_1" }, turn: { id: "trn_1", status: "succeeded" } } });
    expect(received.map((e) => [e.seq, e.type])).toEqual([
      [1, "turn.started"],
      [2, "agent.update"],
      [3, "agent.update"],
    ]);
    expect(ends).toHaveLength(1);
    expect(sub.lastSeq).toBe(3);
    expect(server.requests).toHaveLength(1);
    expect(server.requests[0]).toMatchObject({ url: "/api/sessions/ses_1/events?turn=trn_1", accept: "text/event-stream" });
  });

  it("reconnects with Last-Event-ID after the connection drops", async () => {
    const server = await serve((req, res, attempt) => {
      sseHead(res);
      if (attempt === 1) {
        sendEvent(res, 1);
        sendEvent(res, 2);
        setTimeout(() => req.socket.destroy(), 20);
        return;
      }
      sendEvent(res, 2); // 服务端多发一条也不会重复交付
      sendEvent(res, 3);
      res.write(`event: end\ndata: {}\n\n`);
    });
    const received: number[] = [];
    const errors: { fatal: boolean }[] = [];
    const sub = streamSessionEvents({
      baseUrl: server.url,
      sessionId: "ses_1",
      fetch: fetcher(),
      minBackoffMs: 10,
      onEvent: (e) => received.push(e.seq),
      onError: (info) => errors.push({ fatal: info.fatal }),
    });
    expect((await sub.done).reason).toBe("end");
    expect(received).toEqual([1, 2, 3]);
    expect(server.requests.map((r) => [r.url, r.lastEventId])).toEqual([
      ["/api/sessions/ses_1/events", undefined],
      ["/api/sessions/ses_1/events?after=2", "2"],
    ]);
    expect(errors).toEqual([{ fatal: false }]);
  });

  it("resumes from the given after", async () => {
    const server = await serve((_req, res) => {
      sseHead(res);
      res.write(`event: end\ndata: {}\n\n`);
    });
    const sub = streamSessionEvents({ baseUrl: server.url, sessionId: "s", after: 41, fetch: fetcher(), onEvent: () => {} });
    await sub.done;
    expect(server.requests[0]).toMatchObject({ url: "/api/sessions/s/events?after=41", lastEventId: "41" });
  });

  it("backs off between attempts, doubling up to the maximum", async () => {
    const server = await serve((_req, res, attempt) => {
      if (attempt <= 4) {
        res.writeHead(503, { "Content-Type": "application/problem+json" });
        res.end(JSON.stringify({ type: "about:blank", title: "Service Unavailable", status: 503, detail: "busy", code: "unavailable" }));
        return;
      }
      sseHead(res);
      res.write(`event: end\ndata: {}\n\n`);
    });
    const sub = streamSessionEvents({
      baseUrl: server.url,
      sessionId: "s",
      fetch: fetcher(),
      minBackoffMs: 40,
      maxBackoffMs: 100,
      onEvent: () => {},
    });
    expect((await sub.done).reason).toBe("end");
    const gaps = server.requests.slice(1).map((r, i) => r.at - server.requests[i]!.at);
    expect(gaps).toHaveLength(4);
    // 40 → 80 → 100 → 100（只检查下限，避免机器繁忙时误报）
    expect(gaps[0]).toBeGreaterThanOrEqual(35);
    expect(gaps[1]).toBeGreaterThanOrEqual(75);
    expect(gaps[2]).toBeGreaterThanOrEqual(95);
    expect(gaps[3]).toBeGreaterThanOrEqual(95);
    expect(gaps[3]).toBeLessThan(400);
  });

  it("gives up on 401 without retrying", async () => {
    const server = await serve((_req, res) => {
      res.writeHead(401, { "Content-Type": "application/problem+json" });
      res.end(JSON.stringify({ type: "about:blank", title: "Unauthorized", status: 401, detail: "需要 token", code: "unauthorized" }));
    });
    const errors: unknown[] = [];
    const sub = streamSessionEvents({
      baseUrl: server.url,
      sessionId: "s",
      fetch: fetcher(),
      minBackoffMs: 10,
      onEvent: () => {},
      onError: (info) => errors.push(info),
    });
    const result = (await sub.done) as Extract<StreamResult, { reason: "error" }>;
    expect(result.reason).toBe("error");
    expect(result.error).toBeInstanceOf(ApiError);
    expect(result.error).toMatchObject({ status: 401, code: "unauthorized" });
    expect(server.requests).toHaveLength(1);
    expect(errors).toEqual([{ fatal: true, error: result.error }]);
  });

  it("reconnects when nothing arrives within the idle timeout", async () => {
    const server = await serve((_req, res, attempt) => {
      sseHead(res);
      if (attempt === 1) return; // 一直不发数据
      res.write(`event: end\ndata: {}\n\n`);
    });
    const sub = streamSessionEvents({
      baseUrl: server.url,
      sessionId: "s",
      fetch: fetcher(),
      idleTimeoutMs: 150,
      minBackoffMs: 10,
      onEvent: () => {},
    });
    expect((await sub.done).reason).toBe("end");
    expect(server.requests).toHaveLength(2);
  });

  it("close() ends an open stream", async () => {
    const server = await serve((_req, res) => {
      sseHead(res);
      sendEvent(res, 1);
    });
    const received: number[] = [];
    let resolveFirst!: () => void;
    const first = new Promise<void>((resolve) => (resolveFirst = resolve));
    const sub = streamSessionEvents({
      baseUrl: server.url,
      sessionId: "s",
      fetch: fetcher(),
      onEvent: (e) => {
        received.push(e.seq);
        resolveFirst();
      },
    });
    await first;
    sub.close();
    expect(await sub.done).toEqual({ reason: "closed" });
    expect(received).toEqual([1]);
  });

  it("stops when the abort signal fires", async () => {
    const server = await serve((_req, res) => sseHead(res));
    const controller = new AbortController();
    const sub = streamSessionEvents({ baseUrl: server.url, sessionId: "s", fetch: fetcher(), signal: controller.signal, onEvent: () => {} });
    setTimeout(() => controller.abort(), 30);
    expect(await sub.done).toEqual({ reason: "closed" });
  });
});

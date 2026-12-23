import { mkdtemp, rm, writeFile } from "node:fs/promises";
import http from "node:http";
import type { AddressInfo } from "node:net";
import { homedir } from "node:os";
import path from "node:path";
import { afterEach, describe, expect, it } from "vitest";
import { connect, defaultDataDir, NotRunningError, parseEndpoint, readEndpoint, type Connection } from "./node.js";
import type { Event } from "./types.js";

const cleanups: (() => Promise<void>)[] = [];
afterEach(async () => {
  for (const cleanup of cleanups.splice(0).reverse()) await cleanup();
});

/** /tmp 下的短路径临时目录：macOS 的 socket 路径不能超过 104 字节。 */
async function tempDir(): Promise<string> {
  const dir = await mkdtemp("/tmp/snw-");
  cleanups.push(() => rm(dir, { recursive: true, force: true }));
  return dir;
}

interface Seen {
  method: string;
  url: string;
  host: string | undefined;
  authorization: string | undefined;
  contentType: string | undefined;
  origin: string | undefined;
  body: string;
}

async function startServer(listen: { socket?: string }, seen: Seen[]): Promise<http.Server> {
  const server = http.createServer((req, res) => {
    let body = "";
    req.setEncoding("utf8");
    req.on("data", (chunk: string) => (body += chunk));
    req.on("end", () => {
      seen.push({
        method: req.method ?? "",
        url: req.url ?? "",
        host: req.headers.host,
        authorization: req.headers.authorization,
        contentType: req.headers["content-type"],
        origin: req.headers.origin,
        body,
      });
      if (req.url === "/api/health") {
        res.writeHead(200, { "Content-Type": "application/json" });
        res.end(JSON.stringify({ ok: true, version: "test", uptime_s: 1 }));
      } else if (req.url === "/api/sessions" && req.method === "POST") {
        res.writeHead(202, { "Content-Type": "application/json", Location: "/api/sessions/ses_1" });
        res.end(JSON.stringify({ session: { id: "ses_1", status: "starting" }, turn: { id: "trn_1", status: "queued" } }));
      } else if (req.url?.startsWith("/api/sessions/ses_1/events")) {
        res.writeHead(200, { "Content-Type": "text/event-stream" });
        const event: Event = { seq: 1, session_id: "ses_1", turn_id: "trn_1", type: "turn.started", data: {}, created_at: "" };
        res.write(`id: 1\nevent: turn.started\ndata: ${JSON.stringify(event)}\n\n`);
        res.end(`event: end\ndata: {"turn":{"id":"trn_1"}}\n\n`);
      } else {
        res.writeHead(404, { "Content-Type": "application/problem+json" });
        res.end(JSON.stringify({ type: "about:blank", title: "Not Found", status: 404, detail: "no", code: "not_found" }));
      }
    });
  });
  await new Promise<void>((resolve) => {
    if (listen.socket) server.listen(listen.socket, resolve);
    else server.listen(0, "127.0.0.1", resolve);
  });
  cleanups.push(() => new Promise((resolve) => server.close(() => resolve())));
  return server;
}

function track(connection: Connection): Connection {
  cleanups.push(() => connection.close());
  return connection;
}

describe("endpoint.json", () => {
  it("parses the fields written by serve", () => {
    expect(
      parseEndpoint(
        JSON.stringify({ unix: "/tmp/x/workbench.sock", tcp: "127.0.0.1:8790", pid: 42, version: "v1", started_at: "2026-12-23T00:00:00Z" }),
      ),
    ).toEqual({ unix: "/tmp/x/workbench.sock", tcp: "127.0.0.1:8790", pid: 42, version: "v1", started_at: "2026-12-23T00:00:00Z" });
  });

  it("tolerates missing optional fields", () => {
    expect(parseEndpoint('{"unix":"/s"}')).toEqual({ unix: "/s", tcp: "", pid: 0, version: "", started_at: "" });
  });

  it("rejects invalid content", () => {
    expect(() => parseEndpoint("{")).toThrow(/不是合法的 JSON/);
    expect(() => parseEndpoint('{"tcp":"127.0.0.1:1"}')).toThrow(/缺少 unix/);
  });

  it("reports a stopped service when endpoint.json is missing", async () => {
    const dir = await tempDir();
    const error = await readEndpoint(dir).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(NotRunningError);
    expect((error as Error).message).toContain("sn-workbench start");
    await expect(connect({ dataDir: dir })).rejects.toBeInstanceOf(NotRunningError);
  });
});

describe("defaultDataDir", () => {
  it("prefers SN_WORKBENCH_HOME", () => {
    expect(defaultDataDir({ SN_WORKBENCH_HOME: "/tmp/snw-home" })).toBe("/tmp/snw-home");
    expect(defaultDataDir({ SN_WORKBENCH_HOME: "~/elsewhere" })).toBe(path.join(homedir(), "elsewhere"));
  });

  it("falls back to ~/.sn/workbench", () => {
    expect(defaultDataDir({})).toBe(path.join(homedir(), ".sn", "workbench"));
    expect(defaultDataDir({ SN_WORKBENCH_HOME: "  " })).toBe(path.join(homedir(), ".sn", "workbench"));
  });
});

describe("connect", () => {
  it("talks to the service over the Unix socket without a token", async () => {
    const dir = await tempDir();
    const socket = path.join(dir, "workbench.sock");
    const seen: Seen[] = [];
    await startServer({ socket }, seen);
    await writeFile(path.join(dir, "endpoint.json"), JSON.stringify({ unix: socket, tcp: "", pid: process.pid, version: "t", started_at: "" }));
    await writeFile(path.join(dir, "token"), "abc123\n");

    const connection = track(await connect({ dataDir: dir }));
    expect(connection.transport).toBe("unix");
    expect(connection.baseUrl).toBe("http://local");
    expect(await connection.client.health()).toEqual({ ok: true, version: "test", uptime_s: 1 });
    const created = await connection.client.createSession({ agent: "mock", workspace: "/tmp/w", prompt: "hi", mode: "read-only" });
    expect(created.session.id).toBe("ses_1");
    await expect(connection.client.getSession("missing")).rejects.toMatchObject({ status: 404, code: "not_found" });

    expect(seen.map((s) => [s.method, s.url, s.host, s.authorization])).toEqual([
      ["GET", "/api/health", "local", undefined],
      ["POST", "/api/sessions", "local", undefined],
      ["GET", "/api/sessions/missing", "local", undefined],
    ]);
    expect(seen[1]!.contentType).toBe("application/json");
    expect(JSON.parse(seen[1]!.body)).toEqual({ agent: "mock", workspace: "/tmp/w", prompt: "hi", mode: "read-only" });
    // Node 的 fetch 不会自己加 Origin，写请求不会被同源检查拦下
    expect(seen.map((s) => s.origin)).toEqual([undefined, undefined, undefined]);

    const received: Event[] = [];
    const sub = connection.subscribe("ses_1", { onEvent: (e) => received.push(e) });
    expect(await sub.done).toEqual({ reason: "end", data: { turn: { id: "trn_1" } } });
    expect(received.map((e) => e.type)).toEqual(["turn.started"]);
  });

  it("uses the TCP address and the bearer token when tcp is set", async () => {
    const dir = await tempDir();
    const seen: Seen[] = [];
    const server = await startServer({}, seen);
    const { port } = server.address() as AddressInfo;
    await writeFile(
      path.join(dir, "endpoint.json"),
      JSON.stringify({ unix: path.join(dir, "none.sock"), tcp: `127.0.0.1:${port}`, pid: 1, version: "t", started_at: "" }),
    );
    await writeFile(path.join(dir, "token"), "f00dfeed\n");
    const connection = track(await connect({ dataDir: dir, tcp: true }));
    expect(connection.transport).toBe("tcp");
    expect(connection.baseUrl).toBe(`http://127.0.0.1:${port}`);
    await connection.client.health();
    const sub = connection.subscribe("ses_1", { onEvent: () => {} });
    await sub.done;
    expect(seen.map((s) => [s.url, s.host, s.authorization])).toEqual([
      ["/api/health", `127.0.0.1:${port}`, "Bearer f00dfeed"],
      ["/api/sessions/ses_1/events", `127.0.0.1:${port}`, "Bearer f00dfeed"],
    ]);
  });

  it("refuses TCP when the service has no TCP listener", async () => {
    const dir = await tempDir();
    await writeFile(path.join(dir, "endpoint.json"), JSON.stringify({ unix: "/tmp/none.sock", tcp: "" }));
    await expect(connect({ dataDir: dir, tcp: true })).rejects.toThrow(/没有开 TCP/);
  });

  it("reads the data directory from SN_WORKBENCH_HOME", async () => {
    const dir = await tempDir();
    const socket = path.join(dir, "workbench.sock");
    await startServer({ socket }, []);
    await writeFile(path.join(dir, "endpoint.json"), JSON.stringify({ unix: socket, tcp: "" }));
    const connection = track(await connect({ env: { SN_WORKBENCH_HOME: dir } }));
    expect(connection.dataDir).toBe(dir);
    expect((await connection.client.health()).ok).toBe(true);
  });
});

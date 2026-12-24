import { describe, expect, it } from "vitest";
import { createWorkbenchClient, type FetchLike } from "./client.js";
import { ApiError, errorMessage, isApiError } from "./errors.js";

interface Recorded {
  method: string;
  url: string;
  headers: Headers;
  body: unknown;
}

function fakeServer(respond: (req: Recorded) => Response | Promise<Response>) {
  const calls: Recorded[] = [];
  const fetch: FetchLike = async (request) => {
    const text = request.body ? await request.text() : "";
    const recorded: Recorded = {
      method: request.method,
      url: request.url,
      headers: request.headers,
      body: text ? JSON.parse(text) : undefined,
    };
    calls.push(recorded);
    return respond(recorded);
  };
  return { calls, client: createWorkbenchClient({ baseUrl: "http://local/", fetch }) };
}

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { "Content-Type": "application/json" } });

describe("createWorkbenchClient", () => {
  it("sends each call to the documented endpoint", async () => {
    const { calls, client } = fakeServer((req) => {
      if (req.url.endsWith("/api/agents")) return json({ agents: [{ id: "mock" }] });
      return json({ ok: true });
    });
    await client.health();
    await client.getConfig();
    await client.listDirs({ path: "/tmp/ws" });
    await client.listDirs({ hidden: true });
    expect(await client.listAgents()).toEqual([{ id: "mock" }]);
    await client.probeAgent("mock");
    await client.listSessions({ status: "busy", agent: "", limit: 50 });
    await client.getSession("ses_1");
    await client.createSession({ agent: "mock", workspace: "/tmp/ws", prompt: "hi", mode: "read-only" });
    await client.createSession({ agent: "mock", workspace: "/tmp/ws", mode: "ask" }, { wait: "10m" });
    await client.updateSession("ses_1", { model: "mock-large" });
    await client.createTurn("ses_1", "again");
    await client.getTurn("ses_1", "trn_1");
    await client.listEvents("ses_1", { after: 7, turn: "trn_1" });
    await client.cancel("ses_1");
    await client.cancel("ses_1", "trn_2");
    await client.decidePermission("ses_1", "prm_1", "allow-once");
    await client.closeSession("ses_1");
    await client.deleteSession("ses_1");
    await client.createAuthCode();

    expect(calls.map((c) => `${c.method} ${c.url.replace("http://local", "")}`)).toEqual([
      "GET /api/health",
      "GET /api/config",
      "GET /api/fs/dirs?path=%2Ftmp%2Fws",
      "GET /api/fs/dirs?hidden=true",
      "GET /api/agents",
      "POST /api/agents/mock/probe",
      "GET /api/sessions?status=busy&limit=50",
      "GET /api/sessions/ses_1",
      "POST /api/sessions",
      "POST /api/sessions?wait=10m",
      "PATCH /api/sessions/ses_1",
      "POST /api/sessions/ses_1/turns",
      "GET /api/sessions/ses_1/turns/trn_1",
      "GET /api/sessions/ses_1/events?after=7&turn=trn_1",
      "POST /api/sessions/ses_1/cancel",
      "POST /api/sessions/ses_1/cancel",
      "POST /api/sessions/ses_1/permissions/prm_1",
      "DELETE /api/sessions/ses_1",
      "DELETE /api/sessions/ses_1?purge=true",
      "POST /api/auth/code",
    ]);
    const byPath = (suffix: string, method = "POST") =>
      calls.find((c) => c.method === method && c.url.endsWith(suffix))!;
    expect(byPath("/api/sessions").body).toEqual({ agent: "mock", workspace: "/tmp/ws", prompt: "hi", mode: "read-only" });
    expect(byPath("/api/sessions").headers.get("content-type")).toBe("application/json");
    expect(byPath("/ses_1", "PATCH").body).toEqual({ model: "mock-large" });
    expect(byPath("/turns").body).toEqual({ prompt: "again" });
    expect(calls.filter((c) => c.url.endsWith("/cancel")).map((c) => c.body)).toEqual([{}, { turn_id: "trn_2" }]);
    expect(byPath("/permissions/prm_1").body).toEqual({ optionId: "allow-once" });
    expect(byPath("/events?after=7&turn=trn_1", "GET").headers.get("accept")).toBe("application/json");
    // 没有请求体的请求不带 Content-Type
    expect(byPath("/api/sessions/ses_1", "DELETE").headers.get("content-type")).toBeNull();
    expect(byPath("/api/sessions/ses_1?purge=true", "DELETE").headers.get("content-type")).toBeNull();
  });

  it("encodes path parameters", async () => {
    const { calls, client } = fakeServer(() => json({}));
    await client.getSession("a/b c");
    expect(calls[0]!.url).toBe("http://local/api/sessions/a%2Fb%20c");
  });

  it("throws ApiError with the problem details", async () => {
    const { client } = fakeServer(() =>
      new Response(
        JSON.stringify({
          type: "about:blank",
          title: "Bad Request",
          status: 400,
          detail: "model 只能是 mock-small、mock-large",
          code: "invalid_option_value",
        }),
        { status: 400, headers: { "Content-Type": "application/problem+json" } },
      ),
    );
    const error = await client.createSession({ agent: "mock", workspace: "/w", model: "x", mode: "read-only" }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(isApiError(error, "invalid_option_value")).toBe(true);
    expect(isApiError(error, 400)).toBe(true);
    expect(errorMessage(error)).toBe("model 只能是 mock-small、mock-large");
    expect((error as ApiError).problem?.title).toBe("Bad Request");
  });

  it("lists the validation errors of a 422 problem in the message", async () => {
    const { client } = fakeServer(() =>
      new Response(
        JSON.stringify({
          type: "about:blank",
          title: "Unprocessable Entity",
          status: 422,
          detail: "请求校验失败",
          code: "validation_failed",
          errors: [{ location: "body.mode", message: "expected value to be one of \"read-only, ask\"", value: "x" }],
        }),
        { status: 422, headers: { "Content-Type": "application/problem+json" } },
      ),
    );
    const error = await client.updateSession("ses_1", { title: "t" }).catch((e: unknown) => e);
    expect(isApiError(error, "validation_failed")).toBe(true);
    expect(errorMessage(error)).toBe('请求校验失败（body.mode：expected value to be one of "read-only, ask"）');
  });

  it("maps a non-problem error body to a status-based code", async () => {
    const { client } = fakeServer(() => new Response("upstream down", { status: 502 }));
    const error = (await client.health().catch((e: unknown) => e)) as ApiError;
    expect(error).toMatchObject({ status: 502, code: "internal", detail: "upstream down" });
  });

  it("reports 401 as unauthorized", async () => {
    const { client } = fakeServer(() =>
      new Response(JSON.stringify({ type: "about:blank", title: "Unauthorized", status: 401, detail: "需要登录", code: "unauthorized" }), {
        status: 401,
        headers: { "Content-Type": "application/problem+json" },
      }),
    );
    await expect(client.listSessions()).rejects.toMatchObject({ status: 401, code: "unauthorized" });
  });

  it("wraps network failures", async () => {
    const client = createWorkbenchClient({
      baseUrl: "http://local",
      fetch: async () => {
        throw new TypeError("fetch failed");
      },
    });
    const error = (await client.health().catch((e: unknown) => e)) as ApiError;
    expect(error).toMatchObject({ status: 0, code: "network_error" });
    expect(error.detail).toContain("fetch failed");
  });

  it("passes aborts through unchanged", async () => {
    const controller = new AbortController();
    controller.abort();
    const client = createWorkbenchClient({
      baseUrl: "http://local",
      fetch: async (request) => {
        request.signal.throwIfAborted();
        return json({});
      },
    });
    const error = await client.health({ signal: controller.signal }).catch((e: unknown) => e);
    expect(error).not.toBeInstanceOf(ApiError);
    expect((error as Error).name).toBe("AbortError");
  });

  it("adds configured headers to every request", async () => {
    const calls: Request[] = [];
    const client = createWorkbenchClient({
      baseUrl: "http://127.0.0.1:1",
      headers: { Authorization: "Bearer t0k" },
      fetch: async (request) => {
        calls.push(request);
        return json({ ok: true });
      },
    });
    await client.health();
    expect(calls[0]!.headers.get("authorization")).toBe("Bearer t0k");
  });
});

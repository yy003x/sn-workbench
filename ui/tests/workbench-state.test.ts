import assert from "node:assert/strict";
import test from "node:test";
import { appendRuns, fetchRunPage, filterSkills, ScopeRequests, laterSequence, withScope, subscribeRuntime } from "../src/workbenchState.ts";
import { api, ApiError } from "../src/api.ts";

test("host capabilities exclude retired sources and retain published project skills", () => {
  const retired = {name: "wb-plan", scope: "public", enabled: true, source_exists: true, surface: "retired"};
  const published = {name: "book-intake", scope: "project", project: "books", enabled: true, source_exists: true};
  assert.deepEqual(filterSkills([retired, published], "books"), [published]);
});

test("scope reset aborts old fetches and rejects late responses", () => {
  const requests = new ScopeRequests(), old = requests.capture();
  requests.reset();
  assert.equal(old.signal.aborted, true);
  assert.equal(requests.current(old), false);
  assert.equal(requests.current(requests.capture()), true);
  assert.equal(new URL(withScope("http://local/api", { workspace_cwd: "/a" })).searchParams.has("project"), false);
  assert.equal(new URL(withScope("http://local/api?limit=20", { workspace_cwd: "/b", project_id: "baigong" })).searchParams.get("project"), "baigong");
});

test("sequence uses exact uint64 ordering, pagination appends without duplicates", () => {
  assert.equal(laterSequence("9007199254740992", "9007199254740993"), true);
  for (const value of ["9007199254740992", "-1", "", "18446744073709551616", "1e5"]) assert.equal(laterSequence("9007199254740992", value), false);
  assert.deepEqual(appendRuns([{ run_id: "b" }], [{ run_id: "b" }, { run_id: "a" }]), [{ run_id: "b" }, { run_id: "a" }]);
});

test("SSE retains native reconnect, deduplicates and closes only after final readback", async () => {
  let closed = 0, released: () => void = () => {};
  const source: any = { onmessage: null, onopen: null, onerror: null, close() { closed++; }, addEventListener() {}, removeEventListener() {} };
  const states: boolean[] = [], events: string[] = [];
  const stop = subscribeRuntime("/events", {
    connection: ready => states.push(ready), closeOnSettled: true,
    event: async event => { events.push(event.sequence); if (event.type === "run.settled") await new Promise<void>(resolve => { released = resolve; }); }
  }, () => source);
  source.onopen(); source.onerror();
  assert.equal(closed, 0); assert.deepEqual(states, [true, false]);
  const deliver = (sequence: string, type = "runtime.invalidate") => source.onmessage({ lastEventId: sequence, data: JSON.stringify({ type, sequence }) });
  deliver("9007199254740993"); deliver("9007199254740993"); deliver("9007199254740994", "run.settled");
  await Promise.resolve();
  assert.deepEqual(events, ["9007199254740993", "9007199254740994"]);
  assert.equal(closed, 0);
  released(); await new Promise(resolve => setImmediate(resolve));
  assert.equal(closed, 1); stop(); assert.equal(closed, 1);
  assert.equal(source.onmessage, null);
});

test("lost POST response and retryable errors never replay a submit", async () => {
  const original = globalThis.fetch; let calls = 0;
  try {
    globalThis.fetch = async () => { calls++; throw new TypeError("connection lost"); };
    await assert.rejects(api("/submit", { method: "POST", body: "{}" }));
    assert.equal(calls, 1);
    globalThis.fetch = async () => { calls++; return new Response(JSON.stringify({ detail: { code: "query_incomplete", message: "请刷新", retryable: true } }), { status: 503 }); };
    await assert.rejects(api("/query"), error => error instanceof ApiError && error.status === 503 && error.retryable);
    assert.equal(calls, 2);
  } finally { globalThis.fetch = original; }
});

test("expired cursor is cleared before exactly one fresh GET; other errors stay errors", async () => {
  const calls: string[] = [];
  const result = await fetchRunPage(async cursor => {
    calls.push(cursor);
    if (cursor) throw new ApiError(404, { code: "not_found", message: "cursor gone" });
    return { runs: [] };
  }, "old-cursor", () => calls.push("clear"));
  assert.deepEqual(calls, ["old-cursor", "clear", ""]);
  assert.equal(result.reset, true);
  await assert.rejects(fetchRunPage(async () => { throw new ApiError(503, { code: "query_incomplete", message: "unknown" }); }, "cursor", () => assert.fail("must not clear")));
});

test("failed settled readback retains degraded recovery and never claims completion", async () => {
  let closed = 0;
  const states: boolean[] = [];
  const source: any = { onmessage: null, onopen: null, onerror: null, close() { closed++; }, addEventListener() {}, removeEventListener() {} };
  const close = subscribeRuntime("/events", { connection: ready => states.push(ready), closeOnSettled: true,
    event: async () => { throw new Error("readback unavailable"); }
  }, () => source);
  source.onopen();
  source.onmessage({ lastEventId: "2", data: JSON.stringify({ type: "run.settled", sequence: "2" }) });
  await new Promise(resolve => setImmediate(resolve));
  assert.deepEqual(states, [true, false]);
  assert.equal(closed, 0);
  close();
});

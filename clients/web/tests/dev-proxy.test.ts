import { mkdtemp, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { createApiProxy, fromDevPage } from "../dev-proxy";

describe("网页开发代理", () => {
  const host = "127.0.0.1:5679";
  const origin = `http://${host}`;

  it("仅允许开发页同源访问，包括不带 Origin 的同源 EventSource", () => {
    expect(fromDevPage("POST", { host, origin })).toBe(true);
    expect(fromDevPage("GET", { host, "sec-fetch-site": "same-origin" })).toBe(true);
    expect(fromDevPage("GET", { host, referer: `${origin}/sessions` })).toBe(true);
    expect(fromDevPage("POST", { host })).toBe(false);
    expect(fromDevPage("GET", { host, "sec-fetch-site": "same-site" })).toBe(false);
    expect(fromDevPage("GET", { host: "other.test:5679", origin })).toBe(false);
    for (const other of ["http://localhost:5679", "http://127.0.0.1:5680", "null", "https://other.test"]) {
      expect(fromDevPage("POST", { host, origin: other })).toBe(false);
      expect(fromDevPage("GET", { host, origin: other })).toBe(false);
    }
  });

  it("只使用所选数据目录内明确开启的回环端口", async () => {
    const dir = await mkdtemp(path.join(tmpdir(), "snw-proxy-"));
    const endpoint = (tcp: string) => writeFile(path.join(dir, "endpoint.json"), JSON.stringify({ unix: "/s", tcp }));
    try {
      await expect(createApiProxy(dir)).rejects.toThrow(/没有运行/);
      await endpoint("");
      await expect(createApiProxy(dir)).rejects.toThrow(/TCP/);
      await endpoint("example.com:23456");
      await expect(createApiProxy(dir)).rejects.toThrow(/回环/);
      for (const tcp of ["127.1.2.3:23456", "[::1]:34567"]) {
        await endpoint(tcp);
        expect((await createApiProxy(dir)).target).toBe(`http://${tcp}`);
      }
    } finally {
      await rm(dir, { recursive: true, force: true });
    }
  });
});

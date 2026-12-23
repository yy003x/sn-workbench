import { existsSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";
import { findRepoRoot, requiredArtifacts, startTestServer, testConfig, testRegistry } from "./testing.js";

const here = path.dirname(fileURLToPath(import.meta.url));

/** 服务层严格解析注册表（未知字段报错），这里列出 §5 的全部字段。 */
const REGISTRY_FIELDS = [
  "args",
  "command",
  "env",
  "id",
  "install_hint",
  "isolation",
  "modes",
  "name",
  "notes",
  "requires",
  "sandboxed_exec",
];

describe("test registry", () => {
  const registry = testRegistry("/repo", "/tmp/snw-x/mock-state");

  it("uses exactly the §5 field set", () => {
    for (const agent of registry.agents) {
      expect(Object.keys(agent).sort()).toEqual(REGISTRY_FIELDS);
      expect(Object.keys(agent.env).sort()).toEqual(["pass", "set"]);
      for (const mode of Object.values(agent.modes)) {
        for (const key of Object.keys(mode)) expect(["acp_mode", "config"]).toContain(key);
      }
    }
  });

  it("declares the mock executor with its tier mapping", () => {
    const mock = registry.agents.find((a) => a.id === "mock")!;
    expect(mock.command).toBe("node");
    expect(mock.args).toEqual(["/repo/agents/typescript/mock/dist/main.js"]);
    expect(mock.env.set).toEqual({ SNW_MOCK_STATE_DIR: "/tmp/snw-x/mock-state" });
    expect(Object.fromEntries(Object.entries(mock.modes).map(([tier, m]) => [tier, m.acp_mode]))).toEqual({
      "read-only": "plan",
      "workspace-write": "acceptEdits",
      ask: "default",
      "full-access": "default",
    });
  });

  it("declares the Python example executor with three tiers and no ACP mode", () => {
    const py = registry.agents.find((a) => a.id === "pyexample")!;
    expect(py.command).toBe("/repo/agents/python/.venv/bin/snw-example-agent");
    expect(py.args).toEqual([]);
    expect(Object.keys(py.modes)).toEqual(["read-only", "workspace-write", "ask"]);
    expect(Object.values(py.modes).every((m) => m.acp_mode === undefined)).toBe(true);
  });

  it("writes ids the registry accepts", () => {
    expect(registry.agents.map((a) => a.id).every((id) => /^[a-z0-9-]+$/.test(id))).toBe(true);
  });
});

describe("test config", () => {
  it("opens TCP on a free loopback port only when asked", () => {
    const base = { root: "/repo", agentsFile: "/tmp/snw-x/agents.yaml", workspaceRoot: "/tmp/snw-x/ws" };
    expect(testConfig(base)).toEqual({
      listen: { tcp: "", unix: "" },
      root_dir: "/repo",
      workspace_roots: ["/tmp/snw-x/ws"],
      agents_file: "/tmp/snw-x/agents.yaml",
      policy: { allow_full_access: false, allow_fetch: false },
    });
    expect(testConfig({ ...base, tcp: true, allowFullAccess: true, approvalTimeout: "1s", limits: { idle_timeout: "2s" } })).toMatchObject({
      listen: { tcp: "127.0.0.1:0" },
      policy: { allow_full_access: true },
      limits: { approval_timeout: "1s", idle_timeout: "2s" },
    });
  });
});

describe("startTestServer", () => {
  it("finds the repository root", () => {
    const root = findRepoRoot(here);
    expect(existsSync(path.join(root, "apps", "go.mod"))).toBe(true);
    expect(() => findRepoRoot("/")).toThrow(/找不到仓库根目录/);
  });

  it("lists the build artifacts it needs", () => {
    expect(requiredArtifacts("/repo", "/repo/bin/sn-workbench").map((a) => a.hint)).toEqual([
      "make build",
      "make setup && make build-agents",
      "make setup",
    ]);
  });

  it("fails fast, naming the missing artifact and how to build it", async () => {
    const root = findRepoRoot(here);
    await expect(startTestServer({ root, binary: path.join(root, "bin", "does-not-exist") })).rejects.toThrow(
      /does-not-exist（先运行 make build）/,
    );
  });
});

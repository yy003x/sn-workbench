import { describe, expect, it } from "vitest";
import { parseRunArgs, type RunOptions } from "./args.js";

function ok(argv: string[]): RunOptions {
  const parsed = parseRunArgs(argv);
  if (parsed.kind !== "ok") throw new Error(`应解析成功：${JSON.stringify(parsed)}`);
  return parsed.options;
}

function error(argv: string[]): string {
  const parsed = parseRunArgs(argv);
  if (parsed.kind !== "error") throw new Error(`应解析失败：${JSON.stringify(parsed)}`);
  return parsed.message;
}

describe("parseRunArgs", () => {
  it("parses a new session with every option", () => {
    expect(
      ok([
        "--agent",
        "claude",
        "--workspace",
        "/repo",
        "--model",
        "opus",
        "--effort",
        "high",
        "--mode",
        "ask",
        "--json",
        "--no-stream",
        "--timeout",
        "10m",
        "--tcp",
        "看看当前项目实现了什么",
      ]),
    ).toEqual({
      agent: "claude",
      workspace: "/repo",
      model: "opus",
      effort: "high",
      mode: "ask",
      json: true,
      stream: false,
      timeoutMs: 600_000,
      timeoutText: "10m",
      tcp: true,
      prompt: "看看当前项目实现了什么",
    });
  });

  it("uses defaults and joins positional words", () => {
    expect(ok(["--agent=mock", "hello", "world"])).toEqual({
      agent: "mock",
      json: false,
      stream: true,
      tcp: false,
      prompt: "hello world",
    });
  });

  it("reads the prompt from stdin when it is - or missing", () => {
    expect(ok(["--agent", "mock", "-"]).prompt).toBeNull();
    expect(ok(["--agent", "mock"]).prompt).toBeNull();
    expect(ok(["--agent", "mock", "--", "-x"]).prompt).toBe("-x");
  });

  it("follows up on a session without --agent", () => {
    expect(ok(["--session", "ses_1", "--mode", "workspace-write", "再看看"])).toMatchObject({
      session: "ses_1",
      mode: "workspace-write",
      prompt: "再看看",
    });
    expect(error(["--session", "ses_1", "--agent", "mock", "x"])).toContain("不能再给 --agent 或 --workspace");
    expect(error(["--session", "ses_1", "--workspace", "/w", "x"])).toContain("不能再给 --agent 或 --workspace");
  });

  it("rejects invalid input", () => {
    expect(error(["hello"])).toContain("缺少 --agent");
    expect(error(["--agent", "mock", "--mode", "yolo", "x"])).toContain("--mode 只能是");
    expect(error(["--agent", "mock", "--timeout", "soon", "x"])).toContain("--timeout 必须是大于 0 的时长");
    expect(error(["--agent", "mock", "--timeout", "0s", "x"])).toContain("--timeout");
    expect(error(["--agent", "mock", "--verbose", "x"])).toBe("不认识的选项 --verbose");
    expect(error(["--agent", "  ", "x"])).toBe("--agent 不能为空");
    expect(error(["--agent", "mock", " "])).toBe("指令不能为空");
    expect(error(["x", "--agent"])).toContain("--agent");
  });

  it("asks for help", () => {
    expect(parseRunArgs(["-h"])).toEqual({ kind: "help" });
    expect(parseRunArgs(["--agent", "x", "--help"])).toEqual({ kind: "help" });
  });
});

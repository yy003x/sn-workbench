import { tmpdir } from "node:os";
import path from "node:path";
import { describe, expect, it } from "vitest";
import { acp } from "@snw/agent-kit";
import { configFromEnv, parsePrompt, scenarioOf } from "./agent.js";
import { applyConfig, checkMode, configOptions, defaultConfig, modeState } from "./options.js";
import { burstChunk, chunk, SCENARIOS } from "./scenarios.js";

describe("scenarioOf", () => {
  it("reads the scenario from the first line and defaults to echo", () => {
    expect(scenarioOf("scenario:slow\nrest")).toBe("slow");
    expect(scenarioOf("hello")).toBe("echo");
    expect(scenarioOf("  scenario:edit-in  ")).toBe("edit-in");
    expect(scenarioOf("scenario:")).toBe("echo");
    expect(scenarioOf("say scenario:slow")).toBe("echo");
  });
});

describe("parsePrompt", () => {
  it("splits arguments and body", () => {
    expect(parsePrompt("scenario:slow 250\nbody")).toEqual({
      scenario: "slow",
      args: ["250"],
      body: "body",
      text: "scenario:slow 250\nbody",
    });
    expect(parsePrompt("scenario:fs-read  2   1")).toMatchObject({ args: ["2", "1"], body: "" });
  });

  it("uses the whole text as the echo body when there is no scenario line", () => {
    expect(parsePrompt("line one\nline two")).toEqual({
      scenario: "echo",
      args: [],
      body: "line one\nline two",
      text: "line one\nline two",
    });
  });
});

describe("configFromEnv", () => {
  it("defaults to the system temp dir with load and resume on", () => {
    expect(configFromEnv({})).toEqual({
      stateDir: path.join(tmpdir(), "snw-mock-agent"),
      loadSession: true,
      resumeSession: true,
    });
  });

  it("honours SNW_MOCK_STATE_DIR and the two switches", () => {
    expect(
      configFromEnv({
        SNW_MOCK_STATE_DIR: "/x/state",
        SNW_MOCK_NO_LOAD: "1",
        SNW_MOCK_NO_RESUME: "1",
      }),
    ).toEqual({ stateDir: "/x/state", loadSession: false, resumeSession: false });
  });
});

describe("options", () => {
  it("lists the three native modes", () => {
    const state = modeState("plan");
    expect(state.currentModeId).toBe("plan");
    expect(state.availableModes.map((mode) => mode.id)).toEqual(["default", "plan", "acceptEdits"]);
    expect(() => checkMode("acceptEdits")).not.toThrow();
  });

  it("rejects an unknown mode with the allowed values", () => {
    try {
      checkMode("yolo");
      expect.unreachable();
    } catch (error) {
      expect(error).toBeInstanceOf(acp.RequestError);
      expect((error as acp.RequestError).code).toBe(-32602);
      expect((error as acp.RequestError).data).toMatchObject({
        allowed: ["default", "plan", "acceptEdits"],
      });
    }
  });

  it("describes model and thought_level as select options", () => {
    const options = configOptions(defaultConfig());
    expect(options.map(({ id, category, currentValue }) => ({ id, category, currentValue }))).toEqual([
      { id: "model", category: "model", currentValue: "mock-small" },
      { id: "thought_level", category: "thought_level", currentValue: "medium" },
    ]);
    const values = options.map((option) =>
      option.type === "select" ? option.options.map((value) => ("value" in value ? value.value : "")) : [],
    );
    expect(values).toEqual([
      ["mock-small", "mock-large"],
      ["low", "medium", "high"],
    ]);
  });

  it("applies valid values and rejects unknown ones", () => {
    const base = { sessionId: "s" };
    expect(applyConfig(defaultConfig(), { ...base, configId: "model", value: "mock-large" })).toEqual({
      model: "mock-large",
      thought_level: "medium",
    });
    expect(() => applyConfig(defaultConfig(), { ...base, configId: "model", value: "gpt" })).toThrow(
      acp.RequestError,
    );
    expect(() => applyConfig(defaultConfig(), { ...base, configId: "speed", value: "x" })).toThrow(
      acp.RequestError,
    );
    expect(() =>
      applyConfig(defaultConfig(), { ...base, configId: "model", type: "boolean", value: true }),
    ).toThrow(acp.RequestError);
  });
});

describe("scenario helpers", () => {
  it("chunks by code point", () => {
    expect(chunk("abcdefghij", 4)).toEqual(["abcd", "efgh", "ij"]);
    expect(chunk("你好世界", 3)).toEqual(["你好世", "界"]);
    expect(chunk("", 8)).toEqual([]);
  });

  it("numbers burst chunks with three digits", () => {
    expect(burstChunk(0)).toBe("[000]");
    expect(burstChunk(99)).toBe("[099]");
  });

  it("implements every scenario from the plan", () => {
    const planned = [
      "echo",
      "think",
      "tools",
      "edit-in",
      "edit-out",
      "exec",
      "fetch",
      "switch",
      "fs-direct",
      "env",
      "slow",
      "burst",
      "crash",
      "error",
    ];
    expect(Object.keys(SCENARIOS)).toEqual(expect.arrayContaining(planned));
  });
});

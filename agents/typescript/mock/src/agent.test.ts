import { describe, expect, it } from "vitest";
import { scenarioOf } from "./agent.js";

describe("scenarioOf", () => {
  it("reads the scenario from the first line and defaults to echo", () => {
    expect(scenarioOf("scenario:slow\nrest")).toBe("slow");
    expect(scenarioOf("hello")).toBe("echo");
  });
});

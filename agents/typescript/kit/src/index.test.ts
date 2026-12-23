import { describe, expect, it } from "vitest";
import { ACP_PROTOCOL_VERSION } from "./index.js";

describe("agent-kit", () => {
  it("targets ACP protocol version 1", () => {
    expect(ACP_PROTOCOL_VERSION).toBe(1);
  });
});

import { describe, expect, it } from "vitest";
import { apiBasePath } from "./index.js";

describe("api-client", () => {
  it("exports the API base path", () => {
    expect(apiBasePath).toBe("/api");
  });
});

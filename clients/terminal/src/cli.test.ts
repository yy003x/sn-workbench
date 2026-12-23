import { describe, expect, it } from "vitest";
import { main } from "./cli.js";

describe("main", () => {
  it("reports not implemented and exits with 2", () => {
    let out = "";
    expect(main([], { write: (s: string) => (out += s) })).toBe(2);
    expect(out).toContain("未实现");
  });
});

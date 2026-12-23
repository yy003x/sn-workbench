import { describe, expect, it } from "vitest";
import { main, USAGE } from "./cli.js";
import { FakeWorkbench } from "./testing/fake.js";
import { testIo } from "./testing/streams.js";

describe("main", () => {
  it("prints usage to stderr and exits with 2 without a subcommand", async () => {
    const io = testIo(new FakeWorkbench());
    expect(await main([], io)).toBe(2);
    expect(io.stderr.text).toBe(USAGE);
    expect(io.stdout.text).toBe("");
  });

  it("prints usage to stdout for --help", async () => {
    const io = testIo(new FakeWorkbench());
    expect(await main(["--help"], io)).toBe(0);
    expect(io.stdout.text).toBe(USAGE);
  });

  it("rejects unknown subcommands", async () => {
    const io = testIo(new FakeWorkbench());
    expect(await main(["serve"], io)).toBe(2);
    expect(io.stderr.text).toContain("不认识的子命令");
  });

  it("dispatches run and tui", async () => {
    const io = testIo(new FakeWorkbench());
    expect(await main(["run", "--help"], io)).toBe(0);
    expect(io.stdout.text).toContain("sn-workbench run --agent <id>");
    const tui = testIo(new FakeWorkbench());
    expect(await main(["tui", "--help"], tui)).toBe(0);
    expect(tui.stdout.text).toContain("sn-workbench tui");
  });

  it("refuses to start the TUI without a terminal", async () => {
    const fake = new FakeWorkbench();
    const io = testIo(fake);
    expect(await main(["tui"], io)).toBe(2);
    expect(io.stderr.text).toContain("需要在终端里运行");
    expect(fake.connects).toEqual([]);
  });

  it("reports a TUI connection failure with exit code 1", async () => {
    const fake = new FakeWorkbench();
    fake.connectError = new Error("ECONNREFUSED");
    const io = testIo(fake, { stdinTTY: true, stdoutTTY: true });
    expect(await main(["tui", "--tcp"], io)).toBe(1);
    expect(fake.connects).toEqual([{ tcp: true }]);
    expect(io.stderr.text).toContain("连不上服务：ECONNREFUSED");
  });
});

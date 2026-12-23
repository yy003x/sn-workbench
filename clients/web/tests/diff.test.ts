import { describe, expect, it } from "vitest";
import { diffLines, diffStats, splitLines, toHunks, type DiffLine } from "@/lib/diff";

const show = (lines: readonly DiffLine[]) =>
  lines.map((l) => `${l.type === "add" ? "+" : l.type === "del" ? "-" : " "}${l.text}`);

describe("按行比较", () => {
  it("找出最少的增删", () => {
    expect(show(diffLines("a\nb\nc\n", "a\nB\nc\nd\n"))).toEqual([" a", "-b", "+B", " c", "+d"]);
    expect(show(diffLines("x\ny\nz", "y\nz\nw"))).toEqual(["-x", " y", " z", "+w"]);
    expect(show(diffLines("same\n", "same\n"))).toEqual([" same"]);
  });

  it("oldText 为 null 表示新建文件", () => {
    const lines = diffLines(null, "one\ntwo\n");
    expect(show(lines)).toEqual(["+one", "+two"]);
    expect(lines.map((l) => [l.oldNo, l.newNo])).toEqual([
      [null, 1],
      [null, 2],
    ]);
    expect(diffStats(lines)).toEqual({ added: 2, removed: 0 });
  });

  it("行号分别对应旧文件和新文件", () => {
    const lines = diffLines("a\nb\nc", "a\nc\nd");
    expect(lines.map((l) => [l.type, l.oldNo, l.newNo])).toEqual([
      ["context", 1, 1],
      ["del", 2, null],
      ["context", 3, 2],
      ["add", null, 3],
    ]);
  });

  it("兼容 CRLF，末尾换行不算一行", () => {
    expect(splitLines("a\r\nb\r\n")).toEqual(["a", "b"]);
    expect(splitLines("")).toEqual([]);
  });

  it("只保留变化附近的上下文，相近的块合并", () => {
    const old = Array.from({ length: 40 }, (_, i) => `line ${i + 1}`);
    const next = [...old];
    next[4] = "changed 5";
    next[7] = "changed 8";
    next[30] = "changed 31";
    const hunks = toHunks(diffLines(old.join("\n"), next.join("\n")));
    expect(hunks.map((h) => [h.oldStart, h.oldLines, h.newStart, h.newLines])).toEqual([
      [2, 10, 2, 10],
      [28, 7, 28, 7],
    ]);
    expect(show(hunks[1]!.lines)).toEqual([
      " line 28",
      " line 29",
      " line 30",
      "-line 31",
      "+changed 31",
      " line 32",
      " line 33",
      " line 34",
    ]);
  });

  it("改动很大时退化为整体替换，仍然正确", () => {
    const a = Array.from({ length: 3000 }, (_, i) => `a${i}`).join("\n");
    const b = Array.from({ length: 3000 }, (_, i) => `b${i}`).join("\n");
    const lines = diffLines(a, b);
    expect(diffStats(lines)).toEqual({ added: 3000, removed: 3000 });
  });
});

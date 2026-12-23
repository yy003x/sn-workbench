import { readFileSync } from "node:fs";
import { builtinModules } from "node:module";
import path from "node:path";
import { fileURLToPath } from "node:url";
import { describe, expect, it } from "vitest";

const src = path.dirname(fileURLToPath(import.meta.url));
const IMPORT = /(?:^|\n)\s*(?:import|export)\s[^;]*?\sfrom\s+["']([^"']+)["']|import\(\s*["']([^"']+)["']\s*\)/g;

/** 从 entry 出发，沿相对 import 收集全部模块和它们引用的外部包。 */
function moduleGraph(entry: string): { modules: string[]; packages: Set<string> } {
  const seen = new Set<string>();
  const packages = new Set<string>();
  const visit = (file: string) => {
    if (seen.has(file)) return;
    seen.add(file);
    const text = readFileSync(file, "utf8");
    for (const match of text.matchAll(IMPORT)) {
      const spec = match[1] ?? match[2]!;
      if (spec.startsWith(".")) {
        const target = path.resolve(path.dirname(file), spec.replace(/\.js$/, ""));
        const candidates = [`${target}.ts`, `${target}.d.ts`];
        const found = candidates.find((c) => {
          try {
            readFileSync(c);
            return true;
          } catch {
            return false;
          }
        });
        if (found) visit(found);
      } else {
        packages.add(spec);
      }
    }
  };
  visit(path.join(src, entry));
  return { modules: [...seen].map((m) => path.relative(src, m)).sort(), packages };
}

const NODE_ONLY = new Set(["undici", "eventsource-parser", "eventsource-parser/stream", ...builtinModules]);

describe("entry points", () => {
  it("keeps the browser entry free of undici and Node built-ins", () => {
    const { modules, packages } = moduleGraph("index.ts");
    expect(modules).not.toContain("node.ts");
    expect(modules).not.toContain("testing.ts");
    const offending = [...packages].filter((p) => p.startsWith("node:") || NODE_ONLY.has(p));
    expect(offending).toEqual([]);
    expect([...packages].sort()).toEqual(["openapi-fetch"]);
  });

  it("keeps undici in the Node entry", () => {
    const { packages } = moduleGraph("node.ts");
    expect(packages.has("undici")).toBe(true);
    expect(packages.has("eventsource-parser/stream")).toBe(true);
  });
});

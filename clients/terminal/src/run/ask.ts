/** 从标准输入读一行回答（交互式审批用）。 */
import readline from "node:readline";
import type { InputStream } from "../lib/io.js";

/**
 * 读一行。返回这一行的内容；输入已结束时返回 null；被 signal 中止时返回 undefined。
 *
 * 用 `terminal: false`：终端保持在普通的行模式，Ctrl-C 仍然由终端转成 SIGINT，交给 run 的信号处理。
 */
export function readLine(input: InputStream, signal: AbortSignal): Promise<string | null | undefined> {
  return new Promise((resolve) => {
    if (signal.aborted) {
      resolve(undefined);
      return;
    }
    const rl = readline.createInterface({ input, terminal: false });
    let settled = false;
    const settle = (value: string | null | undefined) => {
      if (settled) return;
      settled = true;
      signal.removeEventListener("abort", onAbort);
      rl.close();
      resolve(value);
    };
    const onAbort = () => settle(undefined);
    signal.addEventListener("abort", onAbort, { once: true });
    rl.once("line", (line) => settle(line));
    rl.once("close", () => settle(null));
  });
}

/** 把回答理解成允许或拒绝；看不懂时返回 null。 */
export function parseVerdict(answer: string): "allow" | "reject" | null {
  const text = answer.trim().toLowerCase();
  if (["y", "yes", "a", "allow", "是", "允许", "好"].includes(text)) return "allow";
  if (["n", "no", "d", "deny", "reject", "否", "拒绝", "不"].includes(text)) return "reject";
  return null;
}

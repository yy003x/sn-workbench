/** run 的参数（执行计划 §12），用 Node 自带的 util.parseArgs 解析。 */
import { parseArgs } from "node:util";
import { TIERS, type Tier } from "@snw/api-client";
import { parseDuration } from "../lib/duration.js";

export const RUN_USAGE = `用法：sn-workbench run --agent <id> [选项] <指令>
      sn-workbench run --session <会话 id> [选项] <指令>

新建会话执行一轮，或对已有会话追问。过程写到 stderr，最终结果写到 stdout。
指令写成一个参数；写 - 或者不写、并且标准输入不是终端时，从标准输入读取。

选项：
  --agent <id>          执行器，新建会话时必填
  --workspace <目录>    工作区，默认当前目录
  --model <模型>        模型，取值见执行器的探测结果
  --effort <强度>       推理强度
  --mode <权限档>       read-only | workspace-write | ask | full-access，默认 read-only
  --session <id>        对已有会话追问；同时给了 --model、--effort、--mode 时先修改会话
  --json                stdout 每行输出一个事件（JSON），不再输出结果文本
  --no-stream           不实时显示过程，结束时只输出结果
  --timeout <时长>      超过这个时长还没结束，就取消这一轮并以 1 退出，例如 90s、10m、1h
  --tcp                 通过 TCP 连接服务（带 token），默认走 Unix socket
  -h, --help            显示帮助

需要审批时：标准输入是终端就用 y/n 询问；不是终端就把待审批的内容写到 stderr，以 3 退出。
按 Ctrl-C 会先取消这一轮，再以 130 退出；再按一次立即退出。

退出码：0 成功；1 失败（包括连不上服务、超时）；2 参数错误；3 需要审批但无法交互；130 已取消
`;

export interface RunOptions {
  agent?: string;
  workspace?: string;
  model?: string;
  effort?: string;
  /** 新建会话时默认 read-only；追问时只在明确给出时修改会话。 */
  mode?: Tier;
  session?: string;
  json: boolean;
  /** 实时显示过程（--no-stream 时为 false）。 */
  stream: boolean;
  timeoutMs?: number;
  /** --timeout 的原文，用于提示。 */
  timeoutText?: string;
  tcp: boolean;
  /** 指令；为 null 表示从标准输入读取。 */
  prompt: string | null;
}

export type ParsedRunArgs =
  | { kind: "ok"; options: RunOptions }
  | { kind: "help" }
  | { kind: "error"; message: string };

export function parseRunArgs(argv: readonly string[]): ParsedRunArgs {
  let parsed;
  try {
    parsed = parseArgs({
      args: [...argv],
      allowPositionals: true,
      strict: true,
      options: {
        agent: { type: "string" },
        workspace: { type: "string" },
        model: { type: "string" },
        effort: { type: "string" },
        mode: { type: "string" },
        session: { type: "string" },
        json: { type: "boolean" },
        "no-stream": { type: "boolean" },
        timeout: { type: "string" },
        tcp: { type: "boolean" },
        help: { type: "boolean", short: "h" },
      },
    });
  } catch (error) {
    return { kind: "error", message: parseErrorText(error) };
  }
  const { values, positionals } = parsed;
  if (values.help) return { kind: "help" };

  const nonEmpty = (name: string, value: string | undefined): string | undefined | Error => {
    if (value === undefined) return undefined;
    const trimmed = value.trim();
    return trimmed === "" ? new Error(`--${name} 不能为空`) : trimmed;
  };
  const fields: Record<"agent" | "workspace" | "model" | "effort" | "session", string | undefined> = {
    agent: undefined,
    workspace: undefined,
    model: undefined,
    effort: undefined,
    session: undefined,
  };
  for (const name of Object.keys(fields) as (keyof typeof fields)[]) {
    const value = nonEmpty(name, values[name]);
    if (value instanceof Error) return { kind: "error", message: value.message };
    fields[name] = value;
  }

  let mode: Tier | undefined;
  if (values.mode !== undefined) {
    if (!(TIERS as readonly string[]).includes(values.mode)) {
      return { kind: "error", message: `--mode 只能是 ${TIERS.join("、")}，收到 ${JSON.stringify(values.mode)}` };
    }
    mode = values.mode as Tier;
  }

  if (fields.session) {
    if (fields.agent || fields.workspace) {
      return { kind: "error", message: "--session 是对已有会话追问，不能再给 --agent 或 --workspace" };
    }
  } else if (!fields.agent) {
    return { kind: "error", message: "缺少 --agent：新建会话要指定执行器（或者用 --session 对已有会话追问）" };
  }

  let timeoutMs: number | undefined;
  if (values.timeout !== undefined) {
    const ms = parseDuration(values.timeout);
    if (ms === null) {
      return { kind: "error", message: `--timeout 必须是大于 0 的时长，例如 90s、10m、1h30m，收到 ${JSON.stringify(values.timeout)}` };
    }
    timeoutMs = ms;
  }

  let prompt: string | null;
  if (positionals.length === 0 || (positionals.length === 1 && positionals[0] === "-")) {
    prompt = null;
  } else {
    prompt = positionals.join(" ");
    if (prompt.trim() === "") return { kind: "error", message: "指令不能为空" };
  }

  return {
    kind: "ok",
    options: {
      ...definedOnly(fields),
      ...(mode ? { mode } : {}),
      json: values.json ?? false,
      stream: !(values["no-stream"] ?? false),
      ...(timeoutMs !== undefined ? { timeoutMs, timeoutText: values.timeout!.trim() } : {}),
      tcp: values.tcp ?? false,
      prompt,
    },
  };
}

function definedOnly<T extends Record<string, string | undefined>>(record: T): Partial<Record<keyof T, string>> {
  const out: Partial<Record<keyof T, string>> = {};
  for (const [key, value] of Object.entries(record)) {
    if (value !== undefined) out[key as keyof T] = value;
  }
  return out;
}

/** parseArgs 的英文报错换成中文说明。 */
function parseErrorText(error: unknown): string {
  const code = (error as { code?: string }).code;
  const message = error instanceof Error ? error.message : String(error);
  const option = /'(-{1,2}[^' ]+)/.exec(message)?.[1];
  switch (code) {
    case "ERR_PARSE_ARGS_UNKNOWN_OPTION":
      return `不认识的选项 ${option ?? ""}`.trim();
    case "ERR_PARSE_ARGS_INVALID_OPTION_VALUE":
      return option ? `选项 ${option} 的值不对：${message}` : message;
    default:
      return message;
  }
}

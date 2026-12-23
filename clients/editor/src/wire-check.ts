/**
 * 测试用：按 ACP 的 zod 定义严格检查桥写到 stdout 的每条消息。
 *
 * SDK 的客户端只校验收到的请求和通知的参数，不校验响应；zod 定义本身也很宽松
 * （出错的数组元素被跳过，出错的可选字段被换成默认值）。所以这里解析之后再比较：
 * 原始消息里的每个字段都必须原样留在解析结果里，否则就是不在协议里或取值无效。
 * 别的客户端（比如 Go SDK）解码同样的消息时没有这么宽松。
 */
import { createRequire } from "node:module";
import path from "node:path";
import { pathToFileURL } from "node:url";
import { parseJsonRpcLines } from "./test-support.js";

interface Issue {
  path: PropertyKey[];
  message: string;
}

interface Schema {
  safeParse(value: unknown): { success: true; data: unknown } | { success: false; error: { issues: Issue[] } };
}

/** 桥对编辑器请求的回复：请求的方法 → zod 定义的名字。 */
const RESPONSE_SCHEMAS: Record<string, string> = {
  initialize: "zInitializeResponse",
  "session/new": "zNewSessionResponse",
  "session/load": "zLoadSessionResponse",
  "session/list": "zListSessionsResponse",
  "session/set_mode": "zSetSessionModeResponse",
  "session/set_config_option": "zSetSessionConfigOptionResponse",
  "session/prompt": "zPromptResponse",
};

/** 桥发给编辑器的请求和通知：方法 → 参数的 zod 定义的名字。 */
const OUTGOING_SCHEMAS: Record<string, string> = {
  "session/update": "zSessionNotification",
  "session/request_permission": "zRequestPermissionRequest",
  "$/cancel_request": "zCancelRequestNotification",
};

let loaded: Promise<Record<string, Schema | undefined>> | undefined;

/** SDK 生成的 zod 定义（v1）。它不在 SDK 的 exports 里，按文件路径加载。 */
function schemas(): Promise<Record<string, Schema | undefined>> {
  loaded ??= (async () => {
    const entry = createRequire(import.meta.url).resolve("@agentclientprotocol/sdk");
    const file = path.join(path.dirname(entry), "..", "schema", "zod.gen.js");
    return (await import(pathToFileURL(file).href)) as Record<string, Schema | undefined>;
  })();
  return loaded;
}

/**
 * 检查一次对话：fromClient 是编辑器写给桥的内容（用来知道每个回复对应哪个方法），
 * fromAgent 是桥写到 stdout 的内容。返回发现的问题，没有问题时返回空数组。
 */
export async function wireProblems(fromClient: string, fromAgent: string): Promise<string[]> {
  const zod = await schemas();
  const problems: string[] = [];
  const requests = new Map<string | number, string>();
  for (const message of parseJsonRpcLines(fromClient)) {
    if ("method" in message && "id" in message && message.id !== null) requests.set(message.id, message.method);
  }

  const check = (name: string, value: unknown, where: string) => {
    const schema = zod[name];
    if (!schema) {
      problems.push(`${where}：SDK 里没有 ${name}`);
      return;
    }
    const result = schema.safeParse(value);
    if (!result.success) {
      for (const issue of result.error.issues) {
        problems.push(`${where}：${issue.path.map(String).join(".") || "（根）"}：${issue.message}`);
      }
      return;
    }
    keptIn(value, result.data, where, problems);
  };

  parseJsonRpcLines(fromAgent).forEach((message, index) => {
    const where = `stdout 第 ${index + 1} 条消息`;
    if ("method" in message) {
      const name = OUTGOING_SCHEMAS[message.method];
      if (!name) problems.push(`${where}：意外的方法 ${message.method}`);
      else check(name, message.params, `${where}（${message.method}）`);
      return;
    }
    const id = "id" in message ? message.id : undefined;
    const method = id === undefined || id === null ? undefined : requests.get(id);
    if (!method) {
      problems.push(`${where}：回复了不存在的请求 ${JSON.stringify(id)}`);
      return;
    }
    if ("error" in message && message.error) {
      if ("result" in message) problems.push(`${where}：同时有 result 和 error`);
      const { code, message: text } = message.error as { code?: unknown; message?: unknown };
      if (!Number.isInteger(code) || typeof text !== "string" || text === "") {
        problems.push(`${where}（${method} 的错误）：error 需要整数 code 和非空 message`);
      }
      return;
    }
    const name = RESPONSE_SCHEMAS[method];
    if (!name) problems.push(`${where}：意外地回复了 ${method}`);
    else check(name, "result" in message ? message.result : undefined, `${where}（${method} 的回复）`);
  });
  return problems;
}

/** raw 里的每个字段都原样出现在 parsed 里（parsed 可以多出默认值）。 */
function keptIn(raw: unknown, parsed: unknown, where: string, problems: string[], at = ""): void {
  const here = () => `${where}：${at || "（根）"}`;
  if (raw === undefined) return;
  if (Array.isArray(raw)) {
    if (!Array.isArray(parsed) || parsed.length !== raw.length) {
      problems.push(`${here()}：数组里有元素不符合协议，被丢弃了`);
      return;
    }
    raw.forEach((item, index) => keptIn(item, parsed[index], where, problems, `${at}[${index}]`));
    return;
  }
  if (raw !== null && typeof raw === "object") {
    if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
      problems.push(`${here()}：对象被解析成了 ${JSON.stringify(parsed)}`);
      return;
    }
    for (const [key, value] of Object.entries(raw)) {
      if (value === undefined) continue;
      const next = at ? `${at}.${key}` : key;
      if (!(key in parsed)) {
        problems.push(`${where}：${next}：不在协议里，或取值无效被丢弃了`);
        continue;
      }
      keptIn(value, (parsed as Record<string, unknown>)[key], where, problems, next);
    }
    return;
  }
  if (!Object.is(raw, parsed)) problems.push(`${here()}：${JSON.stringify(raw)} 被解析成了 ${JSON.stringify(parsed)}`);
}

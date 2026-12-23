/**
 * 生成和界面操作等价的 curl 命令。命令走 Unix socket（本人进程免 token），
 * 所以复制出去的文本里永远不会出现 token。
 */
import type { CreateSessionRequest, PatchSessionRequest, Tier } from "@snw/api-client";

/** 表单里的新建会话参数：权限档可能还没选（预览 curl 时），没选时请求里不写，服务端按 read-only 处理。 */
export type CreateSessionInput = Omit<CreateSessionRequest, "mode"> & { mode?: Tier | undefined };

/** curl 走 Unix socket 时的主机名，和 api-client 的 `http://local` 一致。 */
const UNIX_ORIGIN = "http://local";
/** 同步等待的时长，最长 max_wait（服务端会截断）。 */
export const CURL_WAIT = "10m";

/** 单引号包起来，内部的单引号写成 '\'' */
export function shellQuote(value: string): string {
  return `'${value.replaceAll("'", `'\\''`)}'`;
}

/** socket 路径；还不知道时用默认数据目录下的路径（双引号，让 shell 展开 $HOME）。 */
function socketArg(socket: string | null | undefined): string {
  return socket ? shellQuote(socket) : `"$HOME/.sn/workbench/workbench.sock"`;
}

function lines(parts: string[]): string {
  return parts.join(" \\\n  ");
}

function enc(id: string): string {
  return encodeURIComponent(id);
}

/** 按 agent、workspace、model、effort、mode、title、prompt 的顺序排列，去掉没填的字段。 */
export function createSessionBody(input: CreateSessionInput): CreateSessionInput {
  const body: CreateSessionInput = { agent: input.agent, workspace: input.workspace };
  if (input.model) body.model = input.model;
  if (input.effort) body.effort = input.effort;
  if (input.mode) body.mode = input.mode;
  if (input.title?.trim()) body.title = input.title.trim();
  if (input.prompt?.trim()) body.prompt = input.prompt;
  return body;
}

/** 新建会话；有 prompt 时同步等到这一轮结束（或需要审批）。 */
export function createSessionCurl(socket: string | null | undefined, input: CreateSessionInput): string {
  const body = createSessionBody(input);
  const query = body.prompt ? `?wait=${CURL_WAIT}` : "";
  return lines([
    `curl -sS --unix-socket ${socketArg(socket)}`,
    `-X POST ${shellQuote(`${UNIX_ORIGIN}/api/sessions${query}`)}`,
    `-H 'Content-Type: application/json'`,
    `-d ${shellQuote(JSON.stringify(body))}`,
  ]);
}

/** 追问；同步等到这一轮结束（或需要审批）。 */
export function createTurnCurl(socket: string | null | undefined, sessionId: string, prompt: string): string {
  return lines([
    `curl -sS --unix-socket ${socketArg(socket)}`,
    `-X POST ${shellQuote(`${UNIX_ORIGIN}/api/sessions/${enc(sessionId)}/turns?wait=${CURL_WAIT}`)}`,
    `-H 'Content-Type: application/json'`,
    `-d ${shellQuote(JSON.stringify({ prompt }))}`,
  ]);
}

/** 查看会话：会话、最近的轮次和待审批项。 */
export function getSessionCurl(socket: string | null | undefined, sessionId: string): string {
  return `curl -sS --unix-socket ${socketArg(socket)} ${shellQuote(`${UNIX_ORIGIN}/api/sessions/${enc(sessionId)}`)}`;
}

/** 以 SSE 订阅会话的全部事件（从头回放，之后实时推送）。 */
export function eventsCurl(socket: string | null | undefined, sessionId: string): string {
  return lines([
    `curl -sSN --unix-socket ${socketArg(socket)}`,
    `-H 'Accept: text/event-stream'`,
    shellQuote(`${UNIX_ORIGIN}/api/sessions/${enc(sessionId)}/events`),
  ]);
}

/** 修改模型、推理强度、权限档或标题。 */
export function patchSessionCurl(socket: string | null | undefined, sessionId: string, body: PatchSessionRequest): string {
  return lines([
    `curl -sS --unix-socket ${socketArg(socket)}`,
    `-X PATCH ${shellQuote(`${UNIX_ORIGIN}/api/sessions/${enc(sessionId)}`)}`,
    `-H 'Content-Type: application/json'`,
    `-d ${shellQuote(JSON.stringify(body))}`,
  ]);
}

/** 取消运行中和排队中的全部轮次。 */
export function cancelCurl(socket: string | null | undefined, sessionId: string): string {
  return lines([
    `curl -sS --unix-socket ${socketArg(socket)}`,
    `-X POST ${shellQuote(`${UNIX_ORIGIN}/api/sessions/${enc(sessionId)}/cancel`)}`,
    `-H 'Content-Type: application/json'`,
    `-d '{}'`,
  ]);
}

/** 对一个审批项做决定。 */
export function decideCurl(
  socket: string | null | undefined,
  sessionId: string,
  permissionId: string,
  optionId: string,
): string {
  return lines([
    `curl -sS --unix-socket ${socketArg(socket)}`,
    `-X POST ${shellQuote(`${UNIX_ORIGIN}/api/sessions/${enc(sessionId)}/permissions/${enc(permissionId)}`)}`,
    `-H 'Content-Type: application/json'`,
    `-d ${shellQuote(JSON.stringify({ optionId }))}`,
  ]);
}

import createClient, { type Client } from "openapi-fetch";
import { ApiError } from "./errors.js";
import type { paths } from "./schema.js";
import type {
  Agent,
  AuthCode,
  CancelResult,
  Config,
  CreateSessionRequest,
  DirListing,
  EventPage,
  Health,
  Permission,
  Session,
  SessionDetail,
  SessionList,
  Turn,
  TurnResult,
  PatchSessionRequest,
  SessionCreated,
  SessionStatus,
} from "./types.js";

/** openapi-fetch 使用的全部路径（`make gen` 生成）。 */
export type ApiPaths = paths;

/** 基于 openapi-fetch 的原始客户端，路径和参数都有类型检查。 */
export type RawClient = Client<ApiPaths>;

/** openapi-fetch 调用 fetch 的方式：传入已构造好的 Request。 */
export type FetchLike = (input: Request) => Promise<Response>;

export interface WorkbenchClientOptions {
  /** 服务地址，例如浏览器里的 `location.origin`、Unix socket 的 `http://local`、`http://127.0.0.1:8790`。 */
  baseUrl: string;
  /** 自定义 fetch，例如走 Unix socket 的 undici fetch；默认用全局 fetch。 */
  fetch?: FetchLike;
  /** 每个请求都带上的请求头，例如 `Authorization`。 */
  headers?: Record<string, string>;
}

export interface CallOptions {
  signal?: AbortSignal;
}

export interface ListSessionsParams {
  status?: SessionStatus;
  agent?: string;
  workspace?: string;
  limit?: number;
  cursor?: string;
}

export interface ListEventsParams {
  after?: number;
  limit?: number;
  turn?: string;
}

export interface StartTurnOptions extends CallOptions {
  /** 同步等待：`1` 或时长（例如 `10m`），最长 `max_wait`。 */
  wait?: string;
}

/** 三个界面共用的 API 客户端。每个方法在出错时抛出 {@link ApiError}。 */
export interface WorkbenchClient {
  readonly baseUrl: string;
  /** 原始的 openapi-fetch 客户端，需要读取响应头或状态码时使用。 */
  readonly raw: RawClient;
  health(options?: CallOptions): Promise<Health>;
  getConfig(options?: CallOptions): Promise<Config>;
  listDirs(params?: { path?: string; hidden?: boolean }, options?: CallOptions): Promise<DirListing>;
  listAgents(options?: CallOptions): Promise<Agent[]>;
  probeAgent(id: string, options?: CallOptions): Promise<Agent>;
  listSessions(params?: ListSessionsParams, options?: CallOptions): Promise<SessionList>;
  getSession(id: string, options?: CallOptions): Promise<SessionDetail>;
  /** 有 prompt 时返回 {@link TurnResult}（200 或 202），没有 prompt 时返回 {@link SessionCreated}（201）。 */
  createSession(body: CreateSessionRequest, options?: StartTurnOptions): Promise<TurnResult | SessionCreated>;
  updateSession(id: string, body: PatchSessionRequest, options?: CallOptions): Promise<Session>;
  createTurn(id: string, prompt: string, options?: StartTurnOptions): Promise<TurnResult>;
  getTurn(id: string, turnId: string, options?: CallOptions): Promise<Turn>;
  listEvents(id: string, params?: ListEventsParams, options?: CallOptions): Promise<EventPage>;
  cancel(id: string, turnId?: string, options?: CallOptions): Promise<CancelResult>;
  decidePermission(id: string, permissionId: string, optionId: string, options?: CallOptions): Promise<Permission>;
  closeSession(id: string, options?: CallOptions): Promise<Session>;
  /** 关闭后删除会话：轮次、事件、审批记录和执行器的 stderr 日志一并删除，不能恢复。返回删除前的会话。 */
  deleteSession(id: string, options?: CallOptions): Promise<Session>;
  createAuthCode(options?: CallOptions): Promise<AuthCode>;
}

type Result<T> = { data?: T; error?: unknown; response: Response };

async function unwrap<T>(pending: Promise<Result<T>>): Promise<T> {
  let result: Result<T>;
  try {
    result = await pending;
  } catch (error) {
    throw ApiError.fromNetwork(error);
  }
  if (!result.response.ok || result.error !== undefined) {
    throw ApiError.fromResponse(result.response, result.error);
  }
  return result.data as T;
}

/**
 * 同 {@link unwrap}，但指定响应体的类型：新建会话、追问和事件列表的 200 响应在 OpenAPI 里还有一种
 * `text/event-stream`，这里的调用都不请求 SSE（不带 `stream`，事件列表带 `Accept: application/json`），
 * 响应体一定是 JSON。
 */
function unwrapJson<T>(pending: Promise<Result<unknown>>): Promise<T> {
  return unwrap(pending) as Promise<T>;
}

function waitQuery(options: StartTurnOptions | undefined): { wait?: string } | undefined {
  return options?.wait ? { wait: options.wait } : undefined;
}

export function createWorkbenchClient(options: WorkbenchClientOptions): WorkbenchClient {
  const baseUrl = options.baseUrl.replace(/\/+$/, "");
  const raw = createClient<ApiPaths>({
    baseUrl,
    ...(options.fetch ? { fetch: options.fetch } : {}),
    ...(options.headers ? { headers: options.headers } : {}),
  });

  return {
    baseUrl,
    raw,
    health: (o) => unwrap(raw.GET("/api/health", { signal: o?.signal })),
    getConfig: (o) => unwrap(raw.GET("/api/config", { signal: o?.signal })),
    listDirs: (params, o) =>
      unwrap(
        raw.GET("/api/fs/dirs", {
          params: { query: compact({ path: params?.path, hidden: params?.hidden ? true : undefined }) },
          signal: o?.signal,
        }),
      ),
    listAgents: async (o) => (await unwrap(raw.GET("/api/agents", { signal: o?.signal }))).agents,
    probeAgent: (id, o) =>
      unwrap(raw.POST("/api/agents/{id}/probe", { params: { path: { id } }, signal: o?.signal })),
    listSessions: (params, o) =>
      unwrap(raw.GET("/api/sessions", { params: { query: compact(params) }, signal: o?.signal })),
    getSession: (id, o) => unwrap(raw.GET("/api/sessions/{id}", { params: { path: { id } }, signal: o?.signal })),
    createSession: (body, o) =>
      unwrapJson<TurnResult | SessionCreated>(
        raw.POST("/api/sessions", { params: { query: waitQuery(o) }, body, signal: o?.signal }),
      ),
    updateSession: (id, body, o) =>
      unwrap(raw.PATCH("/api/sessions/{id}", { params: { path: { id } }, body, signal: o?.signal })),
    createTurn: (id, prompt, o) =>
      unwrapJson<TurnResult>(
        raw.POST("/api/sessions/{id}/turns", {
          params: { path: { id }, query: waitQuery(o) },
          body: { prompt },
          signal: o?.signal,
        }),
      ),
    getTurn: (id, turnId, o) =>
      unwrap(raw.GET("/api/sessions/{id}/turns/{turnId}", { params: { path: { id, turnId } }, signal: o?.signal })),
    listEvents: (id, params, o) =>
      unwrapJson<EventPage>(
        raw.GET("/api/sessions/{id}/events", {
          params: {
            path: { id },
            query: compact({
              after: params?.after === undefined ? undefined : String(params.after),
              limit: params?.limit,
              turn: params?.turn,
            }),
          },
          headers: { Accept: "application/json" },
          signal: o?.signal,
        }),
      ),
    cancel: (id, turnId, o) =>
      unwrap(
        raw.POST("/api/sessions/{id}/cancel", {
          params: { path: { id } },
          body: turnId ? { turn_id: turnId } : {},
          signal: o?.signal,
        }),
      ),
    decidePermission: (id, permissionId, optionId, o) =>
      unwrap(
        raw.POST("/api/sessions/{id}/permissions/{permissionId}", {
          params: { path: { id, permissionId } },
          body: { optionId },
          signal: o?.signal,
        }),
      ),
    closeSession: (id, o) =>
      unwrap(raw.DELETE("/api/sessions/{id}", { params: { path: { id } }, signal: o?.signal })),
    deleteSession: (id, o) =>
      unwrap(raw.DELETE("/api/sessions/{id}", { params: { path: { id }, query: { purge: true } }, signal: o?.signal })),
    createAuthCode: (o) => unwrap(raw.POST("/api/auth/code", { signal: o?.signal })),
  };
}

/** 去掉值为 undefined 或空字符串的字段，避免发出 `?status=` 这样的空参数。 */
function compact<T extends object>(params: T | undefined): T | undefined {
  if (!params) return undefined;
  const out: Record<string, unknown> = {};
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== "") out[key] = value;
  }
  return out as T;
}

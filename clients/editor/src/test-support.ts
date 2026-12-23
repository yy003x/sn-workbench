// 测试共用的假服务和编辑器端，不参与构建（见 tsconfig.build.json 的 exclude）。
import { PassThrough } from "node:stream";
import * as acp from "@agentclientprotocol/sdk";
import {
  ApiError,
  FINISHED_TURN_STATUSES,
  type Agent,
  type CreateSessionRequest,
  type Event,
  type ListEventsParams,
  type ListSessionsParams,
  type PatchSessionRequest,
  type Permission,
  type PermissionOption,
  type Session,
  type SessionStatus,
  type Turn,
  type TurnStatus,
} from "@snw/api-client";
import type { ConnectionSubscribeOptions, NodeEventSubscription, StreamResult } from "@snw/api-client/node";
import { Bridge, type BridgeApi, type BridgeOptions, type SubscribeFn } from "./bridge.js";
import { createLogger } from "./log.js";
import { nodeToWebReadable, nodeToWebWritable, serveStdio } from "./stdio.js";

export const NOW = "2026-12-23T00:00:00Z";

/** 与测试注册表里的 mock 执行器相同的权限档和配置项，另加一个不暴露的配置项。 */
export function mockAgent(overrides: Partial<Agent> = {}): Agent {
  return {
    id: "mock",
    name: "Mock",
    available: true,
    unavailable_reason: null,
    install_hint: null,
    modes: ["read-only", "workspace-write", "ask"],
    isolation: "full",
    sandboxed_exec: false,
    capabilities: {
      load_session: true,
      resume_session: false,
      list_sessions: false,
      close_session: true,
      prompt: { image: false, audio: false, embedded_context: false },
    },
    config_options: [
      {
        id: "model",
        name: "Model",
        category: "model",
        type: "select",
        current_value: "mock-small",
        options: [
          { value: "mock-small", name: "Mock Small", description: null },
          { value: "mock-large", name: "Mock Large", description: "大一点" },
        ],
      },
      {
        id: "thought_level",
        name: "Thought level",
        category: "thought_level",
        type: "select",
        current_value: "medium",
        options: [
          { value: "low", name: "Low", description: null },
          { value: "medium", name: "Medium", description: null },
          { value: "high", name: "High", description: null },
        ],
      },
      {
        id: "verbosity",
        name: "Verbosity",
        category: null,
        type: "select",
        current_value: "normal",
        options: [{ value: "normal", name: "Normal", description: null }],
      },
    ],
    native_modes: [{ id: "default", name: "Default" }],
    probed_at: NOW,
    probe_error: null,
    ...overrides,
  };
}

export const PERMISSION_OPTIONS: PermissionOption[] = [
  { optionId: "allow-once", name: "Allow once", kind: "allow_once" },
  { optionId: "allow-always", name: "Always allow", kind: "allow_always" },
  { optionId: "reject-once", name: "Reject", kind: "reject_once" },
];

/** 一轮的控制器：脚本用它模拟执行器的输出和服务层的审批。 */
export interface TurnControl {
  readonly turn: Turn;
  readonly prompt: string;
  /** 发一条 agent.update。 */
  update(update: Record<string, unknown>): void;
  /** 发一条需要用户决定的审批，等到决定（选项 id）；审批被取消或过期时为 null。 */
  ask(toolCall: Record<string, unknown>): Promise<string | null>;
  /** 由策略决定的审批：permission.requested 之后紧接着 permission.resolved。 */
  policy(toolCall: Record<string, unknown>, optionId: string): void;
  /** 收到取消请求时完成。 */
  readonly canceled: Promise<void>;
  /** 结束这一轮。 */
  finish(status: TurnStatus, extra?: Partial<Turn>): void;
}

export type TurnScript = (turn: TurnControl) => void | Promise<void>;

interface FakeSessionRecord {
  session: Session;
  turns: Turn[];
  /** 还要被 getSession 查几次才离开 starting。 */
  startPolls: number;
}

interface PendingAsk {
  permission: Permission;
  resolve(optionId: string | null): void;
}

interface RunningTurn {
  turn: Turn;
  cancel(): void;
}

interface Subscriber {
  sessionId: string;
  turn: string | undefined;
  options: ConnectionSubscribeOptions;
  queue: Event[];
  scheduled: boolean;
  closed: boolean;
  finish(result: StreamResult): void;
}

export interface ApiCall {
  method: string;
  args: unknown[];
}

/**
 * 内存里的假服务：实现桥用到的接口，按 §6、§8 的语义维护会话、轮次、审批和事件。
 * 轮次的内容由 {@link FakeService.script} 决定。
 */
export class FakeService {
  agents: Agent[] = [mockAgent()];
  /** 新建的会话要被 getSession 查几次才启动完。 */
  startPolls = 1;
  /** 启动完的状态；failed 时带上 startError。 */
  startStatus: SessionStatus = "ready";
  startError = { code: "agent_auth_required", message: "执行器 mock 需要先登录" };
  /** listEvents 每页最多返回的条数（模拟服务层的分页）。 */
  eventPageSize = 1000;
  /** listSessions 每页的条数。 */
  sessionPageSize = 50;
  /** createTurn 返回前等待的毫秒数（模拟慢请求）。 */
  createTurnDelayMs = 0;
  script: TurnScript = echoScript;

  readonly calls: ApiCall[] = [];
  readonly events: Event[] = [];
  readonly sessions = new Map<string, FakeSessionRecord>();
  readonly permissions = new Map<string, Permission>();
  private readonly asks = new Map<string, PendingAsk>();
  private readonly running = new Map<string, RunningTurn>();
  private readonly subscribers = new Set<Subscriber>();
  private counter = 0;
  private seq = 0;
  private clock = 0;

  readonly api: BridgeApi = {
    listAgents: async () => this.record("listAgents", [], () => this.agents.map(clone)),
    probeAgent: async (id) =>
      this.record("probeAgent", [id], () => {
        const agent = this.agents.find((candidate) => candidate.id === id);
        if (!agent) throw new ApiError(404, "not_found", `执行器不存在：${id}`);
        agent.probed_at = NOW;
        return clone(agent);
      }),
    listSessions: async (params) => this.record("listSessions", [params], () => this.listSessions(params)),
    getSession: async (id) =>
      this.record("getSession", [id], () => {
        const record = this.require(id);
        if (record.session.status === "starting") {
          record.startPolls -= 1;
          if (record.startPolls <= 0) this.finishStart(record);
        }
        return {
          session: clone(record.session),
          turns: record.turns.map(clone),
          pending_permissions: [...this.permissions.values()]
            .filter((p) => p.session_id === id && p.status === "pending")
            .map(clone),
        };
      }),
    createSession: async (body) => this.record("createSession", [body], () => this.createSession(body)),
    updateSession: async (id, body) => this.record("updateSession", [id, body], () => this.updateSession(id, body)),
    createTurn: async (id, prompt) => {
      this.calls.push({ method: "createTurn", args: [id, prompt] });
      if (this.createTurnDelayMs > 0) await sleep(this.createTurnDelayMs);
      return this.createTurn(id, prompt);
    },
    getTurn: async (id, turnId) =>
      this.record("getTurn", [id, turnId], () => {
        const turn = this.require(id).turns.find((candidate) => candidate.id === turnId);
        if (!turn) throw new ApiError(404, "not_found", `轮次不存在：${turnId}`);
        return clone(turn);
      }),
    listEvents: async (id, params) => this.record("listEvents", [id, params], () => this.listEvents(id, params)),
    cancel: async (id, turnId) => this.record("cancel", [id, turnId], () => this.cancel(id, turnId)),
    decidePermission: async (id, permissionId, optionId) =>
      this.record("decidePermission", [id, permissionId, optionId], () => {
        this.require(id);
        const permission = this.permissions.get(permissionId);
        if (!permission) throw new ApiError(404, "not_found", `审批不存在：${permissionId}`);
        if (permission.status !== "pending") {
          throw new ApiError(409, "permission_not_pending", "审批已经有了结果");
        }
        this.resolvePermission(permission, optionId, "user");
        return clone(permission);
      }),
  };

  readonly subscribe: SubscribeFn = (sessionId, options) => {
    let finish!: (result: StreamResult) => void;
    const done = new Promise<StreamResult>((resolve) => {
      finish = resolve;
    });
    const subscriber: Subscriber = {
      sessionId,
      turn: options.turn,
      options,
      queue: [],
      scheduled: false,
      closed: false,
      finish: (result) => {
        if (subscriber.closed) return;
        subscriber.closed = true;
        this.subscribers.delete(subscriber);
        finish(result);
      },
    };
    this.calls.push({ method: "subscribe", args: [sessionId, { turn: options.turn, after: options.after }] });
    // 先补发历史事件，再转发实时事件（与服务层的 SSE 一致）
    for (const event of this.events) {
      if (this.matches(subscriber, event) && event.seq > (options.after ?? 0)) subscriber.queue.push(event);
    }
    this.subscribers.add(subscriber);
    this.schedule(subscriber);
    const subscription: NodeEventSubscription = {
      get lastSeq() {
        return 0;
      },
      done,
      close: () => subscriber.finish({ reason: "closed" }),
    };
    return subscription;
  };

  /** 别处（例如网页）做出的审批决定。 */
  decideElsewhere(permissionId: string, optionId: string): void {
    const permission = this.permissions.get(permissionId);
    if (!permission || permission.status !== "pending") throw new Error(`审批 ${permissionId} 不是 pending`);
    this.resolvePermission(permission, optionId, "user");
  }

  /** 正在等待用户决定的审批。 */
  pendingPermissions(): Permission[] {
    return [...this.permissions.values()].filter((p) => p.status === "pending");
  }

  methods(): string[] {
    return this.calls.map((call) => call.method);
  }

  callsOf(method: string): unknown[][] {
    return this.calls.filter((call) => call.method === method).map((call) => call.args);
  }

  /** 直接在假服务里放一个已经有历史的会话（用于 load 和 list）。 */
  seedSession(overrides: Partial<Session> = {}): Session {
    const session = this.newSessionObject({ agent: "mock", workspace: "/ws/seed", mode: "ask" });
    Object.assign(session, { status: "detached" }, overrides);
    this.sessions.set(session.id, { session, turns: [], startPolls: 0 });
    return clone(session);
  }

  /** 在会话里记一条事件（用于构造历史）。 */
  publish(sessionId: string, turnId: string | null, type: string, data: unknown): Event {
    const event: Event = {
      seq: ++this.seq,
      session_id: sessionId,
      turn_id: turnId,
      type,
      data: clone(data),
      created_at: NOW,
    };
    this.events.push(event);
    for (const subscriber of this.subscribers) {
      if (this.matches(subscriber, event)) {
        subscriber.queue.push(event);
        this.schedule(subscriber);
      }
    }
    return event;
  }

  private record<T>(method: string, args: unknown[], run: () => T): T {
    this.calls.push({ method, args });
    return run();
  }

  private require(id: string): FakeSessionRecord {
    const record = this.sessions.get(id);
    if (!record) throw new ApiError(404, "not_found", `会话不存在：${id}`);
    return record;
  }

  private nextId(prefix: string): string {
    return `${prefix}${String(++this.counter).padStart(4, "0")}`;
  }

  private tick(): string {
    this.clock += 1;
    return new Date(Date.UTC(2026, 11, 23, 0, 0, this.clock)).toISOString();
  }

  private newSessionObject(body: { agent: string; workspace: string; mode: string }): Session {
    const at = this.tick();
    return {
      id: this.nextId("ses_"),
      agent: body.agent,
      workspace: body.workspace,
      mode: body.mode as Session["mode"],
      model: null,
      effort: null,
      title: null,
      status: "starting",
      acp_session_id: null,
      last_error: null,
      created_at: at,
      updated_at: at,
      closed_at: null,
      turn_count: 0,
      pending_permissions: 0,
    };
  }

  private createSession(body: CreateSessionRequest): { session: Session } {
    const agent = this.agents.find((candidate) => candidate.id === body.agent);
    if (!agent) throw new ApiError(400, "unknown_agent", `未知的执行器 ${body.agent}；可用的执行器：mock`);
    const mode = body.mode ?? "read-only";
    if (!agent.modes.includes(mode)) {
      throw new ApiError(400, "mode_not_supported", `执行器 ${agent.id} 不支持权限档 ${mode}`);
    }
    const session = this.newSessionObject({ agent: agent.id, workspace: body.workspace, mode });
    const record: FakeSessionRecord = { session, turns: [], startPolls: this.startPolls };
    if (record.startPolls <= 0) this.finishStart(record);
    this.sessions.set(session.id, record);
    this.publish(session.id, null, "session.created", session);
    return { session: clone(session) };
  }

  private finishStart(record: FakeSessionRecord): void {
    record.session.status = this.startStatus;
    if (this.startStatus === "failed") record.session.last_error = { ...this.startError };
    this.publish(record.session.id, null, "session.status", record.session);
  }

  private updateSession(id: string, body: PatchSessionRequest): Session {
    const record = this.require(id);
    const session = record.session;
    if (session.status === "closed") throw new ApiError(409, "session_closed", "会话已关闭");
    if (session.status === "busy" || session.status === "starting") {
      throw new ApiError(409, "session_busy", "会话有轮次在运行，稍后再改");
    }
    const agent = this.agents.find((candidate) => candidate.id === session.agent);
    if (body.mode !== undefined && !agent?.modes.includes(body.mode)) {
      throw new ApiError(400, "mode_not_supported", `执行器 ${session.agent} 不支持权限档 ${body.mode}`);
    }
    const check = (category: string, name: string, value: string | undefined) => {
      if (value === undefined) return;
      const option = agent?.config_options.find((candidate) => candidate.category === category);
      const allowed = option?.options.map((candidate) => candidate.value) ?? [];
      if (!allowed.includes(value)) {
        throw new ApiError(400, "invalid_option_value", `${name} 的取值 "${value}" 无效，允许的取值：${allowed.join("、")}`);
      }
    };
    check("model", "model", body.model);
    check("thought_level", "effort", body.effort);
    if (body.mode !== undefined) session.mode = body.mode;
    if (body.model !== undefined) session.model = body.model;
    if (body.effort !== undefined) session.effort = body.effort;
    if (body.title !== undefined) session.title = body.title.trim() || null;
    session.updated_at = this.tick();
    return clone(session);
  }

  private createTurn(id: string, prompt: string) {
    const record = this.require(id);
    const session = record.session;
    if (session.status === "closed") throw new ApiError(409, "session_closed", "会话已关闭");
    const turn: Turn = {
      id: this.nextId("trn_"),
      session_id: id,
      index: record.turns.length + 1,
      prompt,
      status: "queued",
      stop_reason: null,
      result_text: null,
      error: null,
      usage: null,
      created_at: this.tick(),
      started_at: null,
      finished_at: null,
    };
    record.turns.push(turn);
    session.turn_count += 1;
    session.status = "busy";
    session.updated_at = this.tick();
    this.publish(id, turn.id, "turn.queued", turn);
    setImmediate(() => void this.runTurn(record, turn));
    return { session: clone(session), turn: clone(turn), pending_permissions: [] };
  }

  private async runTurn(record: FakeSessionRecord, turn: Turn): Promise<void> {
    if (turn.status !== "queued") return; // 排队时已被取消
    let cancel!: () => void;
    const canceled = new Promise<void>((resolve) => {
      cancel = resolve;
    });
    this.running.set(turn.id, { turn, cancel });
    turn.status = "running";
    turn.started_at = this.tick();
    this.publish(turn.session_id, turn.id, "turn.started", turn);
    const sessionId = turn.session_id;
    const finish = (status: TurnStatus, extra: Partial<Turn> = {}) => {
      if (FINISHED_TURN_STATUSES.has(turn.status)) return;
      Object.assign(turn, { status, finished_at: this.tick() }, extra);
      this.running.delete(turn.id);
      // 这一轮没有回复的审批记为过期
      for (const ask of [...this.asks.values()]) {
        if (ask.permission.turn_id === turn.id) this.resolvePermission(ask.permission, null, "shutdown");
      }
      record.session.status = "ready";
      record.session.updated_at = this.tick();
      this.publish(sessionId, turn.id, "turn.finished", turn);
    };
    const newPermission = (toolCall: Record<string, unknown>, expires: boolean): Permission => ({
      id: this.nextId("prm_"),
      session_id: sessionId,
      turn_id: turn.id,
      tool_call: toolCall,
      options: PERMISSION_OPTIONS.map(clone),
      status: "pending",
      decision_option_id: null,
      decided_by: null,
      created_at: this.tick(),
      expires_at: expires ? "2026-12-23T01:00:00Z" : null,
      decided_at: null,
    });
    const control: TurnControl = {
      turn,
      prompt: turn.prompt,
      update: (update) => this.publish(sessionId, turn.id, "agent.update", update),
      ask: (toolCall) => {
        const permission = newPermission(toolCall, true);
        this.permissions.set(permission.id, permission);
        turn.status = "awaiting_approval";
        return new Promise<string | null>((resolve) => {
          this.asks.set(permission.id, { permission, resolve });
          this.publish(sessionId, turn.id, "permission.requested", permission);
        });
      },
      policy: (toolCall, optionId) => {
        const permission = newPermission(toolCall, false);
        this.permissions.set(permission.id, permission);
        this.publish(sessionId, turn.id, "permission.requested", permission);
        Object.assign(permission, { status: "resolved", decision_option_id: optionId, decided_by: "policy", decided_at: NOW });
        this.publish(sessionId, turn.id, "permission.resolved", permission);
      },
      canceled,
      finish,
    };
    try {
      await this.script(control);
    } catch (error) {
      finish("failed", { error: { code: "agent_error", message: error instanceof Error ? error.message : String(error) } });
    }
  }

  private resolvePermission(permission: Permission, optionId: string | null, decidedBy: Permission["decided_by"]): void {
    Object.assign(permission, {
      status: decidedBy === "shutdown" ? "expired" : "resolved",
      decision_option_id: optionId,
      decided_by: decidedBy,
      decided_at: NOW,
    });
    const ask = this.asks.get(permission.id);
    this.asks.delete(permission.id);
    const turn = this.running.get(permission.turn_id)?.turn;
    if (turn && turn.status === "awaiting_approval") turn.status = "running";
    this.publish(permission.session_id, permission.turn_id, "permission.resolved", permission);
    ask?.resolve(optionId);
  }

  private cancel(id: string, turnId: string | undefined) {
    const record = this.require(id);
    const canceled: string[] = [];
    // 排队中的轮次直接变为 canceled，不接触执行器（§6）
    for (const turn of record.turns) {
      if (turn.status !== "queued" || (turnId && turn.id !== turnId)) continue;
      Object.assign(turn, { status: "canceled", finished_at: this.tick() });
      record.session.status = "ready";
      canceled.push(turn.id);
      this.publish(id, turn.id, "turn.finished", turn);
    }
    for (const running of [...this.running.values()]) {
      if (running.turn.session_id !== id || (turnId && running.turn.id !== turnId)) continue;
      canceled.push(running.turn.id);
      for (const ask of [...this.asks.values()]) {
        if (ask.permission.turn_id === running.turn.id) this.resolvePermission(ask.permission, null, "user");
      }
      running.cancel();
    }
    return { canceled_turns: canceled };
  }

  private listSessions(params: ListSessionsParams | undefined) {
    const all = [...this.sessions.values()]
      .map((record) => record.session)
      .filter((session) => !params?.agent || session.agent === params.agent)
      .filter((session) => !params?.workspace || session.workspace === params.workspace)
      .sort((a, b) => b.updated_at.localeCompare(a.updated_at));
    const start = params?.cursor ? Number(params.cursor) : 0;
    const page = all.slice(start, start + this.sessionPageSize);
    const next = start + page.length < all.length ? String(start + page.length) : null;
    return { sessions: page.map(clone), next_cursor: next };
  }

  private listEvents(id: string, params: ListEventsParams | undefined) {
    this.require(id);
    const after = params?.after ?? 0;
    const limit = Math.min(params?.limit ?? 200, this.eventPageSize);
    const events = this.events.filter((event) => event.session_id === id && event.seq > after).slice(0, limit);
    return { events: events.map(clone), next_after: events.at(-1)?.seq ?? after };
  }

  private matches(subscriber: Subscriber, event: Event): boolean {
    return event.session_id === subscriber.sessionId && (!subscriber.turn || event.turn_id === subscriber.turn);
  }

  /** 异步、按顺序把事件交给订阅者；这一轮结束时发 end。 */
  private schedule(subscriber: Subscriber): void {
    if (subscriber.scheduled || subscriber.closed) return;
    subscriber.scheduled = true;
    setImmediate(() => {
      subscriber.scheduled = false;
      while (!subscriber.closed && subscriber.queue.length > 0) {
        const event = subscriber.queue.shift() as Event;
        subscriber.options.onEvent(clone(event));
        if (subscriber.turn && event.type === "turn.finished" && event.turn_id === subscriber.turn) {
          const record = this.sessions.get(subscriber.sessionId);
          const data = { session: clone(record?.session), turn: clone(event.data) };
          subscriber.options.onEnd?.(data);
          subscriber.finish({ reason: "end", data });
        }
      }
    });
  }
}

/** 默认脚本：把指令原样分两段回显。 */
export const echoScript: TurnScript = (t) => {
  const half = Math.ceil(t.prompt.length / 2);
  t.update(chunk(t.prompt.slice(0, half)));
  t.update(chunk(t.prompt.slice(half)));
  t.finish("succeeded", { stop_reason: "end_turn", result_text: t.prompt });
};

export function chunk(text: string): Record<string, unknown> {
  return { sessionUpdate: "agent_message_chunk", content: { type: "text", text } };
}

export function clone<T>(value: T): T {
  return value === undefined ? value : (JSON.parse(JSON.stringify(value)) as T);
}

export function sleep(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/** 编辑器怎么回答审批。 */
export type PermissionAnswer = (
  request: acp.RequestPermissionRequest,
  signal: AbortSignal,
) => acp.RequestPermissionResponse | Promise<acp.RequestPermissionResponse>;

export const select =
  (optionId: string): PermissionAnswer =>
  () => ({ outcome: { outcome: "selected", optionId } });

export interface EditorHarness {
  /** SDK 的客户端连接；`agent.request(...)` 调用桥。 */
  connection: acp.ClientConnection;
  updates: acp.SessionNotification[];
  permissionRequests: { request: acp.RequestPermissionRequest; signal: AbortSignal }[];
  /** 编辑器回答审批的方式，默认 cancelled。 */
  onPermission: PermissionAnswer;
  /** 桥写到 stdout 的全部内容。 */
  stdout(): string;
  /** 编辑器写给桥的全部内容（桥的 stdin）。 */
  stdin(): string;
  /** 桥写到 stderr 的日志。 */
  stderr(): string;
  initialize(): Promise<acp.InitializeResponse>;
  newSession(cwd?: string, mcpServers?: acp.McpServer[]): Promise<acp.NewSessionResponse>;
  prompt(sessionId: string, text: string): Promise<acp.PromptResponse>;
  /** 等到收到满足条件的 update（包括已经收到的）。 */
  waitForUpdate(predicate: (n: acp.SessionNotification) => boolean, timeoutMs?: number): Promise<acp.SessionNotification>;
  /** 等到编辑器收到第 count 个审批请求。 */
  waitForPermissionRequests(count: number, timeoutMs?: number): Promise<void>;
  /** 关闭编辑器一侧的 stdin，等桥结束。 */
  close(): Promise<void>;
}

/** 在进程内用两条 PassThrough 模拟 stdio：桥由 serveStdio 运行，编辑器一侧直接用 SDK 的客户端。 */
export function startEditor(fake: FakeService, options: Partial<BridgeOptions> = {}): EditorHarness {
  const toBridge = new PassThrough();
  const fromBridge = new PassThrough();
  let out = "";
  fromBridge.on("data", (data: Buffer) => {
    out += data.toString("utf8");
  });
  let err = "";
  const log = createLogger(
    {
      write: (text: string) => {
        err += text;
      },
    },
    { verbose: true },
  );
  const bridge = new Bridge({
    api: fake.api,
    subscribe: fake.subscribe,
    agent: "mock",
    mode: "ask",
    log,
    startPollMs: 1,
    ...options,
  });
  const served = serveStdio(bridge, toBridge, fromBridge);
  let input = "";
  toBridge.on("data", (data: Buffer) => {
    input += data.toString("utf8");
  });
  const listeners = new Set<() => void>();
  const notify = () => {
    for (const listener of listeners) listener();
  };

  const harness: EditorHarness = {
    connection: undefined as unknown as acp.ClientConnection,
    updates: [],
    permissionRequests: [],
    onPermission: () => ({ outcome: { outcome: "cancelled" } }),
    stdout: () => out,
    stdin: () => input,
    stderr: () => err,
    initialize: () =>
      harness.connection.agent.request(acp.methods.agent.initialize, {
        protocolVersion: acp.PROTOCOL_VERSION,
        clientCapabilities: { fs: { readTextFile: false, writeTextFile: false }, terminal: false },
        clientInfo: { name: "test-editor", version: "1.0.0" },
      }),
    newSession: (cwd = "/ws/a", mcpServers = []) =>
      harness.connection.agent.request(acp.methods.agent.session.new, { cwd, mcpServers }),
    prompt: (sessionId, text) =>
      harness.connection.agent.request(acp.methods.agent.session.prompt, {
        sessionId,
        prompt: [{ type: "text", text }],
      }),
    waitForUpdate: (predicate, timeoutMs = 2000) =>
      waitUntil(() => harness.updates.find(predicate), listeners, timeoutMs, "没有等到符合条件的 update"),
    waitForPermissionRequests: async (count, timeoutMs = 2000) => {
      await waitUntil(
        () => (harness.permissionRequests.length >= count ? true : undefined),
        listeners,
        timeoutMs,
        `没有等到第 ${count} 个审批请求`,
      );
    },
    close: async () => {
      toBridge.end();
      await served;
      harness.connection.close();
    },
  };
  harness.connection = acp
    .client({ name: "test-editor" })
    .onNotification(acp.methods.client.session.update, ({ params }) => {
      harness.updates.push(params);
      notify();
    })
    .onRequest(acp.methods.client.session.requestPermission, async ({ params, signal }) => {
      harness.permissionRequests.push({ request: params, signal });
      notify();
      return harness.onPermission(params, signal);
    })
    .connect(acp.ndJsonStream(nodeToWebWritable(toBridge), nodeToWebReadable(fromBridge)));
  return harness;
}

function waitUntil<T>(check: () => T | undefined, listeners: Set<() => void>, timeoutMs: number, message: string): Promise<T> {
  return new Promise((resolve, reject) => {
    const listener = () => {
      const value = check();
      if (value !== undefined) {
        cleanup();
        resolve(value);
      }
    };
    const timer = setTimeout(() => {
      cleanup();
      reject(new Error(`${message}（${timeoutMs} 毫秒）`));
    }, timeoutMs);
    const cleanup = () => {
      clearTimeout(timer);
      listeners.delete(listener);
    };
    listeners.add(listener);
    listener();
  });
}

/** stdout 的每一行都必须是一条 JSON-RPC 2.0 消息；返回解析后的消息。 */
export function parseJsonRpcLines(text: string): acp.AnyMessage[] {
  if (text.length > 0 && !text.endsWith("\n")) throw new Error("stdout 的最后一行没有换行");
  const lines = text.split("\n").slice(0, -1);
  return lines.map((line, index) => {
    let message: unknown;
    try {
      message = JSON.parse(line);
    } catch {
      throw new Error(`stdout 第 ${index + 1} 行不是 JSON：${line.slice(0, 200)}`);
    }
    const m = message as Record<string, unknown> | null;
    const ok =
      !!m &&
      typeof m === "object" &&
      !Array.isArray(m) &&
      m.jsonrpc === "2.0" &&
      (typeof m.method === "string" || "result" in m || "error" in m);
    if (!ok) throw new Error(`stdout 第 ${index + 1} 行不是 JSON-RPC 消息：${line.slice(0, 200)}`);
    return message as acp.AnyMessage;
  });
}

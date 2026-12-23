/**
 * 测试用的假服务：实现 run 和 TUI 用到的接口调用和事件订阅，行为按执行计划 §8 的契约模拟
 * （异步创建 202、按 `?turn=` 订阅时从头补发并以 end 结束、审批、取消、409 等）。
 * 每一轮由 script 驱动，测试可以换成自己的脚本。不参与构建。
 */
import {
  ApiError,
  FINISHED_TURN_STATUSES,
  type Agent,
  type CancelResult,
  type CreateSessionRequest,
  type Event,
  type PatchSessionRequest,
  type Permission,
  type PermissionOption,
  type Session,
  type SessionCreated,
  type SessionDetail,
  type SessionList,
  type Turn,
  type TurnResult,
} from "@snw/api-client";
import type { ConnectionSubscribeOptions, NodeEventSubscription, StreamResult } from "@snw/api-client/node";
import type { ServiceClient, ServiceConnection } from "../lib/io.js";

export type TurnScript = (turn: FakeTurn) => void | Promise<void>;

export const ALLOW_ONCE: PermissionOption = { optionId: "allow", name: "Allow", kind: "allow_once" };
export const ALLOW_ALWAYS: PermissionOption = { optionId: "allow-always", name: "Always allow", kind: "allow_always" };
export const REJECT_ONCE: PermissionOption = { optionId: "reject", name: "Reject", kind: "reject_once" };
export const DEFAULT_OPTIONS = [ALLOW_ONCE, ALLOW_ALWAYS, REJECT_ONCE];

export function mockAgent(): Agent {
  return {
    id: "mock",
    name: "Mock",
    available: true,
    unavailable_reason: null,
    install_hint: null,
    modes: ["read-only", "workspace-write", "ask", "full-access"],
    isolation: "full",
    sandboxed_exec: false,
    capabilities: {
      load_session: true,
      resume_session: true,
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
          { value: "mock-large", name: "Mock Large", description: null },
        ],
      },
      {
        id: "effort",
        name: "Effort",
        category: "thought_level",
        type: "select",
        current_value: "low",
        options: [
          { value: "low", name: "Low", description: null },
          { value: "high", name: "High", description: null },
        ],
      },
    ],
    native_modes: [
      { id: "plan", name: "Plan" },
      { id: "default", name: "Default" },
    ],
    probed_at: "2026-12-23T00:00:00.000Z",
    probe_error: null,
  };
}

export function unavailableAgent(): Agent {
  return {
    ...mockAgent(),
    id: "pi",
    name: "Pi",
    available: false,
    unavailable_reason: "找不到命令 pi",
    install_hint: "npm install -g pi",
    modes: [],
    capabilities: null,
    config_options: [],
    native_modes: [],
    probed_at: null,
  };
}

interface SessionState {
  session: Session;
  turns: Turn[];
  permissions: Permission[];
  /** 同一个会话的轮次严格串行。 */
  chain: Promise<void>;
}

interface Waiter {
  permission: Permission;
  resolve(optionId: string | null): void;
}

/** 一个正在执行的轮次，供脚本发事件。 */
export class FakeTurn {
  private cancelRequested = false;
  private resolveCanceled!: () => void;
  /** 收到取消请求时完成。 */
  readonly canceled = new Promise<void>((resolve) => (this.resolveCanceled = resolve));
  private resolveDone!: () => void;
  /** 轮次结束时完成。 */
  readonly done = new Promise<void>((resolve) => (this.resolveDone = resolve));

  constructor(
    readonly fake: FakeWorkbench,
    readonly sessionId: string,
    readonly turnId: string,
    readonly prompt: string,
  ) {}

  get turn(): Turn {
    return this.fake.turnOf(this.sessionId, this.turnId);
  }

  get isCanceled(): boolean {
    return this.cancelRequested;
  }

  get finished(): boolean {
    return FINISHED_TURN_STATUSES.has(this.turn.status);
  }

  /** @internal */
  requestCancel(): void {
    this.cancelRequested = true;
    this.resolveCanceled();
  }

  /** @internal */
  markDone(): void {
    this.resolveDone();
  }

  start(): void {
    this.fake.setTurn(this.sessionId, this.turnId, { status: "running", started_at: this.fake.now() });
    this.fake.setSession(this.sessionId, { status: "busy" }, this.turnId);
    this.fake.emit(this.sessionId, this.turnId, "turn.started", this.turn);
  }

  update(update: Record<string, unknown>): void {
    this.fake.emit(this.sessionId, this.turnId, "agent.update", update);
  }

  text(text: string): void {
    this.update({ sessionUpdate: "agent_message_chunk", content: { type: "text", text } });
  }

  thought(text: string): void {
    this.update({ sessionUpdate: "agent_thought_chunk", content: { type: "text", text } });
  }

  tool(toolCallId: string, fields: Record<string, unknown>, first = false): void {
    this.update({ sessionUpdate: first ? "tool_call" : "tool_call_update", toolCallId, ...fields });
  }

  /** 由策略直接决定的审批：先后发 permission.requested 和 permission.resolved。 */
  policyDecision(toolCall: Record<string, unknown>, optionId: string, options = DEFAULT_OPTIONS): Permission {
    return this.fake.recordPolicyDecision(this.sessionId, this.turnId, toolCall, options, optionId);
  }

  /** 请求用户审批：轮次进入 awaiting_approval，返回用户选择的 optionId（被取消或超时为 null）。 */
  ask(toolCall: Record<string, unknown>, options = DEFAULT_OPTIONS): Promise<string | null> {
    return this.fake.requestPermission(this.sessionId, this.turnId, toolCall, options);
  }

  finish(status: string, fields: Partial<Turn> = {}): void {
    this.fake.finishTurn(this.sessionId, this.turnId, status, fields);
  }

  /** 按 echo 的方式回显正文并成功结束。 */
  echo(text = this.prompt, chunk = 8): void {
    const chars = Array.from(text);
    for (let i = 0; i < chars.length; i += chunk) this.text(chars.slice(i, i + chunk).join(""));
    this.finish("succeeded", {
      stop_reason: "end_turn",
      result_text: text,
      usage: { inputTokens: chars.length, outputTokens: chars.length, totalTokens: chars.length * 2 },
    });
  }
}

export const echoScript: TurnScript = (turn) => {
  turn.start();
  turn.echo();
};

let fakeCounter = 0;

export class FakeWorkbench {
  agents: Agent[] = [mockAgent(), unavailableAgent()];
  /** 每个新轮次执行的脚本，默认回显指令。 */
  script: TurnScript = echoScript;
  /** 接口调用记录：方法名和参数。 */
  readonly calls: { method: string; args: unknown[] }[] = [];
  readonly connects: { tcp: boolean }[] = [];
  /** connect 时抛出的错误。 */
  connectError: unknown = null;
  /** 让某个接口调用抛出错误。 */
  readonly failures = new Map<string, unknown>();
  /** 订阅时直接以不可恢复的错误结束。 */
  subscribeError: unknown = null;
  closed = 0;
  readonly turns = new Map<string, FakeTurn>();
  private readonly sessions = new Map<string, SessionState>();
  private readonly events: Event[] = [];
  private readonly subscriptions = new Set<FakeSubscription>();
  private readonly waiters = new Map<string, Waiter>();
  private seq = 0;
  private clock = Date.parse("2026-12-23T08:00:00.000Z");
  private readonly prefix = `${++fakeCounter}`;
  private ids = 0;

  readonly client: ServiceClient = {
    health: async () => this.call("health", [], () => ({ ok: true, version: "test", uptime_s: 1 })),
    listAgents: async () => this.call("listAgents", [], () => clone(this.agents)),
    listSessions: async (params) => this.call("listSessions", [params], () => this.listSessions(params ?? {})),
    getSession: async (id) => this.call("getSession", [id], () => this.detail(id)),
    createSession: async (body, options) => this.call("createSession", [body, options], () => this.createSession(body)),
    updateSession: async (id, body) => this.call("updateSession", [id, body], () => this.updateSession(id, body)),
    createTurn: async (id, prompt, options) => this.call("createTurn", [id, prompt, options], () => this.createTurn(id, prompt)),
    getTurn: async (id, turnId) => this.call("getTurn", [id, turnId], () => clone(this.turnOf(id, turnId))),
    cancel: async (id, turnId) => this.callAsync("cancel", [id, turnId], () => this.cancel(id, turnId)),
    decidePermission: async (id, permissionId, optionId) =>
      this.call("decidePermission", [id, permissionId, optionId], () => this.decide(id, permissionId, optionId)),
    closeSession: async (id) => this.call("closeSession", [id], () => this.closeSession(id)),
  };

  /** 和 `@snw/api-client/node` 的 connect 一样的签名。 */
  readonly connect = async (options: { tcp: boolean }): Promise<ServiceConnection> => {
    this.connects.push(options);
    if (this.connectError) throw this.connectError;
    return {
      transport: options.tcp ? "tcp" : "unix",
      client: this.client,
      subscribe: this.subscribe,
      close: async () => {
        this.closed++;
      },
    };
  };

  readonly subscribe = (sessionId: string, options: ConnectionSubscribeOptions): NodeEventSubscription => {
    this.calls.push({ method: "subscribe", args: [sessionId, { after: options.after, turn: options.turn }] });
    const subscription = new FakeSubscription(this, sessionId, options);
    this.subscriptions.add(subscription);
    subscription.start();
    return subscription;
  };

  // --- 数据 -----------------------------------------------------------------

  now(): string {
    this.clock += 1000;
    return new Date(this.clock).toISOString();
  }

  private id(prefix: string): string {
    return `${prefix}_${this.prefix}x${++this.ids}`;
  }

  /** 预先放一个会话（列表测试用）。 */
  addSession(fields: Partial<Session> & { agent?: string }): Session {
    const id = fields.id ?? this.id("ses");
    const created = this.now();
    const session: Session = {
      id,
      agent: "mock",
      workspace: "/tmp/snw-test/ws",
      mode: "read-only",
      model: null,
      effort: null,
      title: null,
      status: "ready",
      acp_session_id: null,
      last_error: null,
      created_at: created,
      updated_at: created,
      closed_at: null,
      turn_count: 0,
      pending_permissions: 0,
      ...fields,
    };
    this.sessions.set(id, { session, turns: [], permissions: [], chain: Promise.resolve() });
    return clone(session);
  }

  sessionOf(id: string): Session {
    return this.state(id).session;
  }

  turnOf(sessionId: string, turnId: string): Turn {
    const turn = this.state(sessionId).turns.find((t) => t.id === turnId);
    if (!turn) throw new ApiError(404, "not_found", `轮次 ${turnId} 不存在`);
    return turn;
  }

  permissionsOf(sessionId: string): Permission[] {
    return clone(this.state(sessionId).permissions);
  }

  eventsOf(sessionId: string): Event[] {
    return clone(this.events.filter((e) => e.session_id === sessionId));
  }

  /** 最近一个会话（测试里新建的那个）。 */
  lastSession(): Session {
    const all = [...this.sessions.values()];
    if (all.length === 0) throw new Error("还没有会话");
    return clone(all.at(-1)!.session);
  }

  callsOf(method: string): unknown[][] {
    return this.calls.filter((c) => c.method === method).map((c) => c.args);
  }

  private state(id: string): SessionState {
    const state = this.sessions.get(id);
    if (!state) throw new ApiError(404, "not_found", `会话 ${id} 不存在`);
    return state;
  }

  setSession(id: string, fields: Partial<Session>, turnId: string | null = null): void {
    const state = this.state(id);
    const before = state.session.status;
    state.session = { ...state.session, ...fields, updated_at: this.now() };
    if (fields.status && fields.status !== before) this.emit(id, turnId, "session.status", state.session);
  }

  setTurn(sessionId: string, turnId: string, fields: Partial<Turn>): void {
    const state = this.state(sessionId);
    state.turns = state.turns.map((t) => (t.id === turnId ? { ...t, ...fields } : t));
  }

  emit(sessionId: string, turnId: string | null, type: string, data: unknown): Event {
    const event: Event = {
      seq: ++this.seq,
      session_id: sessionId,
      turn_id: turnId,
      type,
      data: clone(data),
      created_at: this.now(),
    };
    this.events.push(event);
    for (const subscription of this.subscriptions) subscription.deliver(event);
    return event;
  }

  // --- 接口 -----------------------------------------------------------------

  private async call<T>(method: string, args: unknown[], run: () => T): Promise<T> {
    this.calls.push({ method, args });
    await Promise.resolve();
    const failure = this.failures.get(method);
    if (failure) throw failure;
    return run();
  }

  private async callAsync<T>(method: string, args: unknown[], run: () => Promise<T>): Promise<T> {
    this.calls.push({ method, args });
    await Promise.resolve();
    const failure = this.failures.get(method);
    if (failure) throw failure;
    return run();
  }

  private listSessions(params: { status?: string; agent?: string; workspace?: string; limit?: number }): SessionList {
    const sessions = [...this.sessions.values()]
      .map((s) => s.session)
      .filter((s) => !params.status || s.status === params.status)
      .filter((s) => !params.agent || s.agent === params.agent)
      .filter((s) => !params.workspace || s.workspace === params.workspace)
      .sort((a, b) => (a.updated_at < b.updated_at ? 1 : a.updated_at > b.updated_at ? -1 : 0))
      .slice(0, params.limit ?? 50);
    return { sessions: clone(sessions), next_cursor: null };
  }

  private detail(id: string): SessionDetail {
    const state = this.state(id);
    return clone({
      session: state.session,
      turns: state.turns.slice(-20),
      pending_permissions: state.permissions.filter((p) => p.status === "pending"),
    });
  }

  private createSession(body: CreateSessionRequest): TurnResult | SessionCreated {
    const agent = this.agents.find((a) => a.id === body.agent);
    if (!agent) throw new ApiError(400, "unknown_agent", `没有执行器 ${body.agent}`);
    if (!agent.available) throw new ApiError(400, "agent_unavailable", `执行器 ${body.agent} 不可用`);
    const mode = body.mode ?? "read-only";
    if (!agent.modes.includes(mode)) throw new ApiError(400, "mode_not_supported", `执行器 ${body.agent} 不支持 ${mode}`);
    const session = this.addSession({
      agent: body.agent,
      workspace: body.workspace,
      mode,
      model: body.model ?? null,
      effort: body.effort ?? null,
      title: body.title ?? (body.prompt ? (body.prompt.split("\n")[0] ?? null) : null),
      status: "starting",
    });
    this.emit(session.id, null, "session.created", this.sessionOf(session.id));
    if (!body.prompt) return { session: clone(this.sessionOf(session.id)) };
    const turn = this.queueTurn(session.id, body.prompt);
    return { session: clone(this.sessionOf(session.id)), turn: clone(turn), pending_permissions: [] };
  }

  private createTurn(id: string, prompt: string): TurnResult {
    const state = this.state(id);
    if (state.session.status === "closed") throw new ApiError(409, "session_closed", "会话已关闭");
    const turn = this.queueTurn(id, prompt);
    return {
      session: clone(state.session),
      turn: clone(turn),
      pending_permissions: clone(state.permissions.filter((p) => p.status === "pending")),
    };
  }

  private queueTurn(sessionId: string, prompt: string): Turn {
    const state = this.state(sessionId);
    const turn: Turn = {
      id: this.id("trn"),
      session_id: sessionId,
      index: state.turns.length + 1,
      prompt,
      status: "queued",
      stop_reason: null,
      result_text: null,
      error: null,
      usage: null,
      created_at: this.now(),
      started_at: null,
      finished_at: null,
    };
    state.turns.push(turn);
    state.session = { ...state.session, turn_count: state.turns.length, updated_at: this.now() };
    this.emit(sessionId, turn.id, "turn.queued", turn);
    const handle = new FakeTurn(this, sessionId, turn.id, prompt);
    this.turns.set(turn.id, handle);
    const script = this.script;
    state.chain = state.chain.then(async () => {
      if (handle.finished) return;
      // 和真实服务一样：请求先返回，轮次再在后台开始
      await new Promise((resolve) => setTimeout(resolve, 0));
      if (handle.finished) return;
      try {
        await script(handle);
      } catch (error) {
        if (!handle.finished) handle.finish("failed", { error: { code: "agent_error", message: String(error) } });
      }
      await handle.done;
    });
    return turn;
  }

  private updateSession(id: string, body: PatchSessionRequest): Session {
    const state = this.state(id);
    if (state.turns.some((t) => !FINISHED_TURN_STATUSES.has(t.status))) {
      throw new ApiError(409, "session_busy", "有轮次在运行");
    }
    const fields: Partial<Session> = {};
    if (body.model !== undefined) fields.model = body.model;
    if (body.effort !== undefined) fields.effort = body.effort;
    if (body.mode !== undefined) fields.mode = body.mode;
    if (body.title !== undefined) fields.title = body.title || null;
    this.setSession(id, fields);
    return clone(this.sessionOf(id));
  }

  private async cancel(id: string, turnId?: string): Promise<CancelResult> {
    const state = this.state(id);
    const targets = state.turns.filter((t) => !FINISHED_TURN_STATUSES.has(t.status) && (!turnId || t.id === turnId));
    const canceled: string[] = [];
    for (const target of targets) {
      const handle = this.turns.get(target.id);
      handle?.requestCancel();
      // 排队中和运行中的轮次都结束为 canceled；待审批项回复 cancelled
      for (const permission of state.permissions) {
        if (permission.turn_id === target.id && permission.status === "pending") this.resolvePermission(id, permission.id, null, "user");
      }
      if (!FINISHED_TURN_STATUSES.has(this.turnOf(id, target.id).status)) {
        this.finishTurn(id, target.id, "canceled", { stop_reason: "cancelled" });
      }
      if (this.turnOf(id, target.id).status === "canceled") canceled.push(target.id);
    }
    return { canceled_turns: canceled };
  }

  private decide(id: string, permissionId: string, optionId: string): Permission {
    const permission = this.state(id).permissions.find((p) => p.id === permissionId);
    if (!permission) throw new ApiError(404, "not_found", `审批 ${permissionId} 不存在`);
    if (permission.status !== "pending") throw new ApiError(409, "permission_not_pending", "审批已经有了结果");
    if (!permission.options.some((o) => o.optionId === optionId)) {
      throw new ApiError(400, "invalid_request", `${optionId} 不是这个审批的选项`);
    }
    return clone(this.resolvePermission(id, permissionId, optionId, "user"));
  }

  private closeSession(id: string): Session {
    this.setSession(id, { status: "closed", closed_at: this.now() });
    return clone(this.sessionOf(id));
  }

  // --- 轮次和审批 -------------------------------------------------------------

  finishTurn(sessionId: string, turnId: string, status: string, fields: Partial<Turn> = {}): void {
    if (FINISHED_TURN_STATUSES.has(this.turnOf(sessionId, turnId).status)) return;
    const resultText =
      fields.result_text !== undefined
        ? fields.result_text
        : this.events
            .filter((e) => e.turn_id === turnId && e.type === "agent.update")
            .map((e) => e.data as { sessionUpdate?: string; content?: { text?: string } })
            .filter((u) => u.sessionUpdate === "agent_message_chunk")
            .map((u) => u.content?.text ?? "")
            .join("") || null;
    this.setTurn(sessionId, turnId, {
      ...fields,
      status: status as Turn["status"],
      result_text: resultText,
      finished_at: this.now(),
    });
    const state = this.state(sessionId);
    for (const permission of state.permissions) {
      if (permission.turn_id === turnId && permission.status === "pending") this.resolvePermission(sessionId, permission.id, null, "user");
    }
    this.emit(sessionId, turnId, "turn.finished", this.turnOf(sessionId, turnId));
    const active = state.turns.some((t) => !FINISHED_TURN_STATUSES.has(t.status));
    if (state.session.status !== "closed") {
      this.setSession(sessionId, { status: active ? "busy" : status === "failed" ? "detached" : "ready" }, turnId);
    }
    this.turns.get(turnId)?.markDone();
  }

  private newPermission(sessionId: string, turnId: string, toolCall: Record<string, unknown>, options: PermissionOption[]): Permission {
    return {
      id: this.id("prm"),
      session_id: sessionId,
      turn_id: turnId,
      tool_call: toolCall,
      options: clone(options),
      status: "pending",
      decision_option_id: null,
      decided_by: null,
      created_at: this.now(),
      expires_at: null,
      decided_at: null,
    };
  }

  recordPolicyDecision(
    sessionId: string,
    turnId: string,
    toolCall: Record<string, unknown>,
    options: PermissionOption[],
    optionId: string,
  ): Permission {
    const requested = this.newPermission(sessionId, turnId, toolCall, options);
    const resolved: Permission = {
      ...requested,
      status: "resolved",
      decision_option_id: optionId,
      decided_by: "policy",
      decided_at: this.now(),
    };
    this.state(sessionId).permissions.push(resolved);
    this.emit(sessionId, turnId, "permission.requested", requested);
    this.emit(sessionId, turnId, "permission.resolved", resolved);
    return clone(resolved);
  }

  requestPermission(
    sessionId: string,
    turnId: string,
    toolCall: Record<string, unknown>,
    options: PermissionOption[],
  ): Promise<string | null> {
    const permission = this.newPermission(sessionId, turnId, toolCall, options);
    permission.expires_at = new Date(Date.now() + 600_000).toISOString();
    const state = this.state(sessionId);
    state.permissions.push(permission);
    state.session = { ...state.session, pending_permissions: state.session.pending_permissions + 1 };
    this.setTurn(sessionId, turnId, { status: "awaiting_approval" });
    const decision = new Promise<string | null>((resolve) => this.waiters.set(permission.id, { permission, resolve }));
    this.emit(sessionId, turnId, "permission.requested", permission);
    return decision;
  }

  /** 给待审批项一个结果（用户、超时或取消），发 permission.resolved。 */
  resolvePermission(sessionId: string, permissionId: string, optionId: string | null, decidedBy: string): Permission {
    const state = this.state(sessionId);
    const index = state.permissions.findIndex((p) => p.id === permissionId);
    const resolved: Permission = {
      ...state.permissions[index]!,
      status: "resolved",
      decision_option_id: optionId,
      decided_by: decidedBy as Permission["decided_by"],
      decided_at: this.now(),
    };
    state.permissions[index] = resolved;
    state.session = { ...state.session, pending_permissions: Math.max(0, state.session.pending_permissions - 1) };
    const turn = this.turnOf(sessionId, resolved.turn_id);
    if (turn.status === "awaiting_approval") this.setTurn(sessionId, resolved.turn_id, { status: "running" });
    this.emit(sessionId, resolved.turn_id, "permission.resolved", resolved);
    const waiter = this.waiters.get(permissionId);
    this.waiters.delete(permissionId);
    waiter?.resolve(optionId);
    return resolved;
  }

  /** @internal */
  endSubscription(subscription: FakeSubscription): void {
    this.subscriptions.delete(subscription);
  }

  /** @internal */
  replay(sessionId: string, after: number, turn: string | undefined): Event[] {
    return this.events.filter((e) => e.session_id === sessionId && e.seq > after && (!turn || e.turn_id === turn));
  }

  /** @internal */
  envelope(sessionId: string, turnId: string): { session: Session; turn: Turn } {
    return clone({ session: this.sessionOf(sessionId), turn: this.turnOf(sessionId, turnId) });
  }
}

/** 模拟 api-client 的 Node 版事件订阅：先补发，再推送实时事件；按轮次订阅时在该轮结束后发 end。 */
class FakeSubscription implements NodeEventSubscription {
  private last: number;
  private started = false;
  private closed = false;
  private queue: Event[] = [];
  private draining = false;
  private resolveDone!: (result: StreamResult) => void;
  readonly done = new Promise<StreamResult>((resolve) => (this.resolveDone = resolve));

  constructor(
    private readonly fake: FakeWorkbench,
    private readonly sessionId: string,
    private readonly options: ConnectionSubscribeOptions,
  ) {
    this.last = options.after ?? 0;
  }

  get lastSeq(): number {
    return this.last;
  }

  start(): void {
    setTimeout(() => {
      if (this.closed) return;
      if (this.fake.subscribeError) {
        this.closed = true;
        this.options.onError?.({ fatal: true, error: this.fake.subscribeError });
        this.fake.endSubscription(this);
        this.resolveDone({ reason: "error", error: this.fake.subscribeError });
        return;
      }
      this.started = true;
      this.options.onOpen?.();
      this.queue.push(...this.fake.replay(this.sessionId, this.last, this.options.turn));
      this.schedule();
    }, 0);
  }

  deliver(event: Event): void {
    if (!this.started || this.closed || event.session_id !== this.sessionId) return;
    if (this.options.turn && event.turn_id !== this.options.turn) return;
    this.queue.push(event);
    this.schedule();
  }

  private schedule(): void {
    if (this.draining) return;
    this.draining = true;
    setTimeout(() => this.drain(), 0);
  }

  private drain(): void {
    this.draining = false;
    while (!this.closed && this.queue.length > 0) {
      const event = this.queue.shift()!;
      if (event.seq <= this.last) continue;
      this.last = event.seq;
      this.options.onEvent(clone(event));
      if (this.options.turn && event.type === "turn.finished" && event.turn_id === this.options.turn) {
        this.closed = true;
        const data = this.fake.envelope(this.sessionId, this.options.turn);
        this.options.onEnd?.(data);
        this.fake.endSubscription(this);
        this.resolveDone({ reason: "end", data });
      }
    }
  }

  close(): void {
    if (this.closed) return;
    this.closed = true;
    this.fake.endSubscription(this);
    this.resolveDone({ reason: "closed" });
  }
}

function clone<T>(value: T): T {
  return value === undefined ? value : (structuredClone(value) as T);
}

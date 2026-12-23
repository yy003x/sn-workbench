/**
 * 编辑器 ACP 桥（执行计划 §12）：对编辑器扮演 ACP agent，对服务层扮演普通的 HTTP 客户端。
 *
 * 所有状态都在服务层：编辑器看到的 sessionId 就是服务层的会话 id，桥只记住这个连接上
 * 新建或加载过的会话，以及正在进行的指令。
 *
 * | 编辑器的请求 | 桥的处理 |
 * |---|---|
 * | initialize | 声明支持 loadSession 和 session/list |
 * | session/new | 用 --agent、cwd、--mode 新建会话，等它启动完；mcpServers 忽略并记日志 |
 * | session/prompt | 新建轮次并订阅这一轮的事件：agent.update 转成 session/update，需要用户决定的审批转成 session/request_permission |
 * | session/cancel | 取消这个连接上正在进行的轮次 |
 * | session/set_mode | PATCH mode（模式就是权限档） |
 * | session/set_config_option | PATCH model 或 effort |
 * | session/load | 按 seq 回放会话的 agent.update，再回复 |
 * | session/list | GET /api/sessions，给了 cwd 时按工作区过滤 |
 */
import * as acp from "@agentclientprotocol/sdk";
import {
  FINISHED_TURN_STATUSES,
  TIERS,
  errorMessage,
  isApiError,
  type Agent,
  type Event,
  type Permission,
  type Session,
  type Tier,
  type Turn,
  type WorkbenchClient,
} from "@snw/api-client";
import type { Connection, NodeEventSubscription } from "@snw/api-client/node";
import type { Logger } from "./log.js";
import {
  configOptions,
  exposedOptions,
  forwardable,
  permissionOptions,
  promptText,
  replayUpdate,
  sessionInfo,
  sessionModes,
  titleFrom,
  toolCallOf,
  toRequestError,
  turnOutcome,
} from "./mapping.js";

/** 桥用到的接口，是 WorkbenchClient 的子集；测试时换成假的实现。 */
export type BridgeApi = Pick<
  WorkbenchClient,
  | "listAgents"
  | "probeAgent"
  | "listSessions"
  | "getSession"
  | "createSession"
  | "updateSession"
  | "createTurn"
  | "getTurn"
  | "listEvents"
  | "cancel"
  | "decidePermission"
>;

/** 订阅会话事件（SSE），见 `@snw/api-client/node` 的 `Connection.subscribe`。 */
export type SubscribeFn = Connection["subscribe"];

export interface BridgeOptions {
  api: BridgeApi;
  subscribe: SubscribeFn;
  /** `--agent`：新建会话用的执行器。 */
  agent: string;
  /** `--mode`：新建会话的权限档。 */
  mode: Tier;
  log: Logger;
  /** initialize 回报的版本。 */
  version?: string;
  /** 新建会话后查询启动状态的间隔，默认 200 毫秒。 */
  startPollMs?: number;
  /** 最多等会话启动多久，默认 120 秒（服务层的握手超时是 60 秒）。 */
  startTimeoutMs?: number;
  /** 事件流连续断开多少次后放弃等待这一轮，默认 10 次（重连退避最长 5 秒，约 40 秒）。 */
  maxStreamFailures?: number;
  /** session/load 回放时每页的事件数，默认 500。 */
  replayPageSize?: number;
}

/** 这个连接上新建或加载过的会话。 */
interface SessionState {
  id: string;
  /** 最近一次从服务层拿到的会话。 */
  session: Session;
  /** 会话的执行器；读取失败时为 undefined，这时没有配置项。 */
  agent: Agent | undefined;
  /** 正在进行的指令。 */
  prompts: Set<PromptRun>;
  /** 已经尝试过用第一条指令设置标题。 */
  titleTried: boolean;
}

/** 一次 session/prompt。 */
interface PromptRun {
  /** 服务层的轮次 id；新建轮次的请求还没返回时为 undefined。 */
  turnId: string | undefined;
  /** 编辑器要求取消（session/cancel 或 $/cancel_request）。 */
  cancelRequested: boolean;
  subscription: NodeEventSubscription | undefined;
  /** 已转给编辑器、还在等回答的审批：审批 id → 撤回请求用的 controller。 */
  permissions: Map<string, AbortController>;
}

export const DEFAULT_VERSION = "0.1.0";

export class Bridge {
  readonly app: acp.AgentApp;
  private readonly options: BridgeOptions;
  private readonly log: Logger;
  private readonly sessions = new Map<string, SessionState>();
  private connection: acp.AgentConnection | undefined;
  private disposed = false;

  constructor(options: BridgeOptions) {
    this.options = options;
    this.log = options.log;
    const m = acp.methods.agent;
    this.app = acp
      .agent({ name: "sn-workbench" })
      .onRequest(m.initialize, ({ params }) => this.initialize(params))
      .onRequest(m.session.new, ({ params }) => this.guard("session/new", () => this.newSession(params)))
      .onRequest(m.session.load, ({ params, client }) =>
        this.guard("session/load", () => this.loadSession(params, client), { sessionId: params.sessionId }),
      )
      .onRequest(m.session.list, ({ params }) => this.guard("session/list", () => this.listSessions(params)))
      .onRequest(m.session.prompt, ({ params, client, signal }) =>
        this.guard("session/prompt", () => this.prompt(params, client, signal), { sessionId: params.sessionId }),
      )
      .onRequest(m.session.setMode, ({ params }) =>
        this.guard("session/set_mode", () => this.setMode(params), { sessionId: params.sessionId }),
      )
      .onRequest(m.session.setConfigOption, ({ params }) =>
        this.guard("session/set_config_option", () => this.setConfigOption(params), { sessionId: params.sessionId }),
      )
      .onNotification(m.session.cancel, ({ params }) => this.cancel(params));
  }

  /** 接上一条 ACP 消息流（通常是 stdio）。连接关闭时自动释放订阅。 */
  connect(stream: acp.Stream): acp.AgentConnection {
    const connection = this.app.connect(stream);
    this.connection = connection;
    void connection.closed.then(() => this.dispose());
    return connection;
  }

  /** 关闭全部事件订阅，撤回还在等编辑器回答的审批。服务层的轮次不受影响。 */
  dispose(): void {
    if (this.disposed) return;
    this.disposed = true;
    for (const state of this.sessions.values()) {
      for (const run of state.prompts) {
        run.subscription?.close();
        for (const controller of run.permissions.values()) controller.abort();
      }
    }
  }

  private get api(): BridgeApi {
    return this.options.api;
  }

  /** 编辑器已经断开。 */
  private get closed(): boolean {
    return this.disposed || (this.connection?.signal.aborted ?? false);
  }

  /** 把错误转成 JSON-RPC 错误（消息用服务层的说明），并记到 stderr。 */
  private async guard<T>(method: string, run: () => Promise<T>, extra?: Record<string, unknown>): Promise<T> {
    try {
      return await run();
    } catch (error) {
      const rpc = toRequestError(error, extra);
      if (this.closed) this.log.debug(`${method} 没有完成（编辑器已断开）：${rpc.message}`);
      else this.log.warn(`${method} 失败：${rpc.message}`);
      throw rpc;
    }
  }

  // ---- initialize ----

  private initialize(params: acp.InitializeRequest): acp.InitializeResponse {
    const info = params.clientInfo;
    const who = info ? `${info.title ?? info.name} ${info.version}` : "编辑器";
    this.log.info(
      `${who} 已连接（ACP 协议版本 ${params.protocolVersion}）；执行器 ${this.options.agent}，权限档 ${this.options.mode}`,
    );
    return {
      protocolVersion: acp.PROTOCOL_VERSION,
      agentCapabilities: {
        loadSession: true,
        // 服务层的指令是纯文本：资源链接和内嵌资源转成文本，图片和音频无法转发
        promptCapabilities: { image: false, audio: false, embeddedContext: true },
        mcpCapabilities: { http: false, sse: false },
        sessionCapabilities: { list: {} },
      },
      authMethods: [],
      agentInfo: {
        name: "sn-workbench",
        title: `sn-workbench（${this.options.agent}）`,
        version: this.options.version || DEFAULT_VERSION,
      },
    };
  }

  // ---- session/new、session/load、session/list ----

  private async newSession(params: acp.NewSessionRequest): Promise<acp.NewSessionResponse> {
    this.ignoreMcpServers(params.mcpServers);
    const created = await this.api.createSession({
      agent: this.options.agent,
      workspace: params.cwd,
      mode: this.options.mode,
    });
    const first = created.session;
    this.log.info(`已新建会话 ${first.id}（执行器 ${first.agent}，工作区 ${first.workspace}，权限档 ${first.mode}）`);
    const [session, agent] = await Promise.all([this.waitStarted(first), this.agentInfo(first.agent)]);
    this.track(session, agent);
    return { sessionId: session.id, modes: sessionModes(agent, session.mode), configOptions: configOptions(agent, session) };
  }

  private async loadSession(params: acp.LoadSessionRequest, client: acp.AgentContext): Promise<acp.LoadSessionResponse> {
    this.ignoreMcpServers(params.mcpServers);
    const { session } = await this.api.getSession(params.sessionId);
    if (params.cwd !== session.workspace) {
      this.log.debug(`编辑器给的 cwd（${params.cwd}）与会话的工作区（${session.workspace}）不同，以会话的工作区为准`);
    }
    const agent = await this.agentInfo(session.agent);
    const state = this.track(session, agent);
    const count = await this.replay(state, client);
    this.log.info(`已加载会话 ${state.id}，回放了 ${count} 条 update`);
    return { modes: sessionModes(agent, session.mode), configOptions: configOptions(agent, session) };
  }

  /** 这个桥代表一个执行器，只列出它的会话；给了 cwd 时再按工作区过滤。 */
  private async listSessions(params: acp.ListSessionsRequest): Promise<acp.ListSessionsResponse> {
    const page = await this.api.listSessions({
      agent: this.options.agent,
      workspace: params.cwd ?? undefined,
      cursor: params.cursor ?? undefined,
    });
    return { sessions: page.sessions.map(sessionInfo), nextCursor: page.next_cursor ?? null };
  }

  private ignoreMcpServers(servers: readonly acp.McpServer[] | undefined): void {
    if (!servers || servers.length === 0) return;
    const names = servers.map((server) => server.name).join("、");
    this.log.info(`忽略编辑器传来的 ${servers.length} 个 MCP 服务器（${names}）：执行器用什么工具由服务层的配置决定`);
  }

  /**
   * 新建会话后，服务层在后台启动执行器（状态为 starting）。等它启动完再回复编辑器：
   * 启动期间改配置会得到 409，启动失败（例如执行器需要登录）也能直接告诉编辑器。
   */
  private async waitStarted(session: Session): Promise<Session> {
    const poll = this.options.startPollMs ?? 200;
    const timeout = this.options.startTimeoutMs ?? 120_000;
    const deadline = Date.now() + timeout;
    let current = session;
    while (current.status === "starting") {
      if (Date.now() >= deadline) {
        this.log.warn(`会话 ${current.id} 过了 ${Math.round(timeout / 1000)} 秒还在启动，先回复编辑器`);
        break;
      }
      await delay(poll);
      current = (await this.api.getSession(current.id)).session;
    }
    if (current.status === "failed") {
      throw new acp.RequestError(-32603, `执行器启动失败：${current.last_error?.message ?? "原因未知"}`, {
        sessionId: current.id,
        code: current.last_error?.code ?? null,
      });
    }
    return current;
  }

  /** 读取执行器的信息（权限档和配置项）；还没探测完时等探测结果。失败时返回 undefined。 */
  private async agentInfo(id: string): Promise<Agent | undefined> {
    try {
      let agent = (await this.api.listAgents()).find((candidate) => candidate.id === id);
      if (agent && agent.available && agent.probed_at === null && !agent.probe_error) {
        this.log.info(`执行器 ${id} 还没有探测完，等待探测结果`);
        agent = await this.api.probeAgent(id);
      }
      if (!agent) this.log.warn(`执行器列表里没有 ${id}：编辑器里只有当前的权限档，没有配置项`);
      return agent;
    } catch (error) {
      this.log.warn(`读取执行器 ${id} 的信息失败：${errorMessage(error)}；编辑器里只有当前的权限档，没有配置项`);
      return undefined;
    }
  }

  private track(session: Session, agent: Agent | undefined): SessionState {
    const existing = this.sessions.get(session.id);
    if (existing) {
      existing.session = session;
      existing.agent = agent;
      return existing;
    }
    const state: SessionState = { id: session.id, session, agent, prompts: new Set(), titleTried: false };
    this.sessions.set(session.id, state);
    return state;
  }

  private requireSession(id: string): SessionState {
    const state = this.sessions.get(id);
    if (!state) {
      throw new acp.RequestError(-32002, `会话 ${id} 不在这个连接上：先用 session/new 新建或用 session/load 加载`, {
        sessionId: id,
      });
    }
    return state;
  }

  /** 按 seq 分页回放会话的事件，返回发给编辑器的 update 条数。 */
  private async replay(state: SessionState, client: acp.AgentContext): Promise<number> {
    const limit = this.options.replayPageSize ?? 500;
    let after = 0;
    let sent = 0;
    for (;;) {
      const page = await this.api.listEvents(state.id, { after, limit });
      let written: Promise<void> = Promise.resolve();
      for (const event of page.events) {
        const update = replayUpdate(event);
        if (!update) continue;
        // 消息按调用顺序写出，这里不必逐条等待；每页结束时等这一页写完（连接断开时最后一条会报错）
        written = client.notify(acp.methods.client.session.update, { sessionId: state.id, update });
        written.catch(() => {});
        sent += 1;
      }
      await written;
      if (page.events.length === 0 || page.next_after <= after) break;
      after = page.next_after;
    }
    return sent;
  }

  // ---- session/set_mode、session/set_config_option ----

  private async setMode(params: acp.SetSessionModeRequest): Promise<acp.SetSessionModeResponse> {
    const state = this.requireSession(params.sessionId);
    if (!(TIERS as readonly string[]).includes(params.modeId)) {
      const allowed = sessionModes(state.agent, state.session.mode).availableModes.map((mode) => mode.id);
      throw new acp.RequestError(-32602, `未知的权限档 ${params.modeId}；可用的权限档：${allowed.join("、")}`, {
        modeId: params.modeId,
        allowed,
      });
    }
    state.session = await this.api.updateSession(state.id, { mode: params.modeId as Tier });
    this.log.info(`会话 ${state.id} 的权限档改为 ${state.session.mode}`);
    return {};
  }

  private async setConfigOption(
    params: acp.SetSessionConfigOptionRequest,
  ): Promise<acp.SetSessionConfigOptionResponse> {
    const state = this.requireSession(params.sessionId);
    const exposed = exposedOptions(state.agent);
    const target = exposed.find((candidate) => candidate.option.id === params.configId);
    if (!target) {
      const allowed = exposed.map((candidate) => candidate.option.id);
      throw new acp.RequestError(
        -32602,
        `不支持的配置项 ${params.configId}；可以修改的配置项：${allowed.join("、") || "无"}`,
        { configId: params.configId, allowed },
      );
    }
    const value = params.value;
    if (typeof value !== "string") {
      throw new acp.RequestError(-32602, `配置项 ${params.configId} 的取值必须是字符串`, {
        configId: params.configId,
        value,
      });
    }
    state.session = await this.api.updateSession(
      state.id,
      target.field === "model" ? { model: value } : { effort: value },
    );
    this.log.info(`会话 ${state.id} 的 ${target.field} 改为 ${value}`);
    return { configOptions: configOptions(state.agent, state.session) };
  }

  // ---- session/prompt、session/cancel ----

  private async prompt(
    params: acp.PromptRequest,
    client: acp.AgentContext,
    signal: AbortSignal,
  ): Promise<acp.PromptResponse> {
    const state = this.requireSession(params.sessionId);
    const { text, skipped } = promptText(params.prompt);
    if (skipped.length > 0) this.log.warn(`忽略不支持的内容块：${skipped.join("、")}`);
    if (!text.trim()) throw new acp.RequestError(-32602, "指令为空", { sessionId: state.id });

    const run: PromptRun = { turnId: undefined, cancelRequested: false, subscription: undefined, permissions: new Map() };
    state.prompts.add(run);
    // 编辑器断开：不再转发，服务层的轮次照常进行（网页里可以接着看）。
    // 编辑器用 $/cancel_request 撤回这个请求：与 session/cancel 一样取消这一轮。
    const onAbort = () => {
      if (this.closed) {
        run.subscription?.close();
        return;
      }
      run.cancelRequested = true;
      if (run.turnId) void this.cancelTurn(state.id, run.turnId);
    };
    signal.addEventListener("abort", onAbort, { once: true });
    try {
      await this.ensureTitle(state, text);
      const result = await this.api.createTurn(state.id, text);
      state.session = result.session;
      run.turnId = result.turn.id;
      this.log.debug(`会话 ${state.id} 开始轮次 ${run.turnId}`);
      if (this.closed) throw new Error("编辑器已断开");
      if (run.cancelRequested) await this.cancelTurn(state.id, run.turnId);
      const turn = await this.followTurn(state, run, client);
      const outcome = turnOutcome(turn, run.cancelRequested);
      if (outcome instanceof acp.RequestError) throw outcome;
      this.log.debug(`轮次 ${turn.id} 结束：${outcome}`);
      return { stopReason: outcome };
    } finally {
      signal.removeEventListener("abort", onAbort);
      state.prompts.delete(run);
      run.subscription?.close();
      for (const controller of run.permissions.values()) controller.abort();
    }
  }

  /** 会话还没有标题时，用第一条指令设置（与服务层带指令新建会话时的规则相同）。失败时忽略。 */
  private async ensureTitle(state: SessionState, prompt: string): Promise<void> {
    if (state.titleTried || state.session.title || state.session.turn_count > 0) return;
    state.titleTried = true;
    const title = titleFrom(prompt);
    if (!title) return;
    try {
      state.session = await this.api.updateSession(state.id, { title });
    } catch (error) {
      this.log.debug(`设置会话 ${state.id} 的标题失败：${errorMessage(error)}`);
    }
  }

  /** 订阅这一轮的事件并转发给编辑器，直到这一轮结束；返回结束时的轮次。 */
  private followTurn(state: SessionState, run: PromptRun, client: acp.AgentContext): Promise<Turn> {
    const turnId = run.turnId as string;
    const maxFailures = this.options.maxStreamFailures ?? 10;
    let finished: Turn | undefined;
    let written: Promise<void> = Promise.resolve();
    let failures = 0;

    const onEvent = (event: Event) => {
      failures = 0;
      switch (event.type) {
        case "agent.update": {
          const update = forwardable(event.data);
          if (!update) {
            this.log.debug(`不转发的 update：${updateKind(event.data)}`);
            return;
          }
          // 消息按调用顺序写出：审批请求一定排在它前面的 update 之后
          written = client
            .notify(acp.methods.client.session.update, { sessionId: state.id, update })
            .catch(() => {});
          return;
        }
        case "permission.requested":
          this.askEditor(state, run, client, event.data as Permission);
          return;
        case "permission.resolved": {
          const id = (event.data as Partial<Permission> | null)?.id;
          if (id) run.permissions.get(id)?.abort();
          return;
        }
        case "turn.finished":
          finished = event.data as Turn;
          return;
        case "error":
          this.log.warn(`服务层报告错误：${describe(event.data)}`);
          return;
      }
    };

    const subscription = this.options.subscribe(state.id, {
      turn: turnId,
      onEvent,
      onOpen: () => {
        failures = 0;
      },
      onError: ({ fatal, error }) => {
        if (fatal) {
          this.log.warn(`订阅轮次 ${turnId} 的事件失败：${errorMessage(error)}`);
          return;
        }
        failures += 1;
        this.log.warn(`轮次 ${turnId} 的事件流断开，正在重连（第 ${failures} 次）：${errorMessage(error)}`);
        if (failures >= maxFailures) run.subscription?.close();
      },
    });
    run.subscription = subscription;

    return subscription.done.then(async (result) => {
      const turn =
        (result.reason === "end" ? turnFromEnd(result.data) : undefined) ??
        finished ??
        (await this.finalTurn(state.id, turnId));
      await written;
      return turn;
    });
  }

  /** 事件流没有等到结束时，直接查这一轮的状态。 */
  private async finalTurn(sessionId: string, turnId: string): Promise<Turn> {
    if (this.closed) throw new Error("编辑器已断开");
    const turn = await this.api.getTurn(sessionId, turnId);
    if (FINISHED_TURN_STATUSES.has(turn.status)) return turn;
    throw new acp.RequestError(
      -32603,
      `与服务的事件流中断，轮次 ${turnId} 还没有结束（${turn.status}），可以在网页里接着看`,
      { sessionId, turnId, status: turn.status },
    );
  }

  /**
   * 需要用户决定的审批转给编辑器，编辑器的选择提交回服务层。
   * 由策略决定的审批（还有轮次正在取消时的审批）没有截止时间，紧接着就是 permission.resolved，不转给编辑器。
   * 审批在别处有了结果（网页、超时、取消）时撤回编辑器的请求，之后到达的回答忽略。
   */
  private askEditor(state: SessionState, run: PromptRun, client: acp.AgentContext, permission: Permission): void {
    if (!permission || permission.status !== "pending" || !permission.expires_at) return;
    if (run.permissions.has(permission.id)) return;
    const controller = new AbortController();
    run.permissions.set(permission.id, controller);
    this.log.info(`审批 ${permission.id} 已转给编辑器`);
    const ignored = () => this.log.info(`审批 ${permission.id} 已在别处有了结果，忽略编辑器的回答`);
    void client
      .request(
        acp.methods.client.session.requestPermission,
        { sessionId: state.id, toolCall: toolCallOf(permission), options: permissionOptions(permission) },
        { cancellationSignal: controller.signal, stopWaitingOnCancel: true },
      )
      .then(async (response) => {
        if (controller.signal.aborted) return ignored();
        if (response.outcome.outcome !== "selected") {
          // 编辑器取消了这一轮：取消由 session/cancel 处理
          this.log.info(`编辑器对审批 ${permission.id} 回答了 cancelled`);
          return;
        }
        const optionId = response.outcome.optionId;
        await this.api.decidePermission(state.id, permission.id, optionId);
        this.log.info(`审批 ${permission.id}：编辑器选择了 ${optionId}`);
      })
      .catch((error: unknown) => {
        if (controller.signal.aborted) return;
        if (isApiError(error, "permission_not_pending")) return ignored();
        this.log.warn(`审批 ${permission.id} 没有完成：${errorMessage(error)}`);
      })
      .finally(() => {
        if (run.permissions.get(permission.id) === controller) run.permissions.delete(permission.id);
      });
  }

  /** session/cancel：取消这个连接上这个会话正在进行的轮次；别处发起的轮次不受影响。 */
  private async cancel(params: acp.CancelNotification): Promise<void> {
    const state = this.sessions.get(params.sessionId);
    if (!state || state.prompts.size === 0) {
      this.log.debug(`会话 ${params.sessionId} 没有进行中的指令，忽略取消`);
      return;
    }
    const pending: Promise<void>[] = [];
    for (const run of state.prompts) {
      run.cancelRequested = true;
      // 轮次还没建好时，prompt 建好轮次后会自己取消
      if (run.turnId) pending.push(this.cancelTurn(state.id, run.turnId));
    }
    await Promise.all(pending);
  }

  private async cancelTurn(sessionId: string, turnId: string): Promise<void> {
    try {
      await this.api.cancel(sessionId, turnId);
      this.log.info(`已取消轮次 ${turnId}`);
    } catch (error) {
      this.log.warn(`取消轮次 ${turnId} 失败：${errorMessage(error)}`);
    }
  }
}

/** SSE `end` 事件的 data（`{session, turn}`）里的轮次。 */
function turnFromEnd(data: unknown): Turn | undefined {
  const turn = (data as { turn?: Turn } | null)?.turn;
  return turn && typeof turn === "object" && typeof turn.status === "string" ? turn : undefined;
}

function updateKind(data: unknown): string {
  const kind = (data as { sessionUpdate?: unknown } | null)?.sessionUpdate;
  return typeof kind === "string" ? kind : "无法识别";
}

function describe(data: unknown): string {
  const info = data as { code?: unknown; message?: unknown } | null;
  if (info && typeof info.message === "string") {
    return typeof info.code === "string" ? `${info.code}：${info.message}` : info.message;
  }
  return JSON.stringify(data);
}

function delay(ms: number): Promise<void> {
  return new Promise((resolve) => setTimeout(resolve, ms));
}

/**
 * 事件 → 时间线。网页和 TUI 共用同一份整理逻辑（执行计划 §12）：
 *
 * - 消息片段和思考片段按轮次拼接：同一轮里连续的同类片段（messageId 相同）拼成一项；
 * - 工具调用按 toolCallId 合并它的后续更新；
 * - 计划以最新一次 plan 为准；
 * - 收到 `permission.requested` 时出现审批项，收到 `permission.resolved` 时消失（轮次里留一条审批记录）。
 *
 * 所有函数都不修改传入的时间线：返回新对象，没有变化的轮次和条目保持原引用，方便 React 按引用比较。
 * 事件按 seq 去重，重复或乱序回放（断线续传）不会产生重复内容。
 *
 * 事件的 data（服务层的约定）：session.* 是 Session，turn.* 是 Turn，permission.* 是 Permission，
 * agent.update 是 ACP 的 update 对象，agent.stderr 是 `{line, dropped?}`，error 是 `{code, message}`。
 * 为了兼容，也接受包在 `{session}`、`{turn}`、`{permission}`、`{update}` 里的写法。
 */
import {
  contentText,
  type AcpUpdate,
  type ContentBlock,
  type PlanEntry,
  type ToolCallContent,
  type ToolCallLocation,
  type ToolCallState,
  type UsageInfo,
} from "./acp.js";
import type { ErrorInfo, Event, Permission, Session, Turn } from "./types.js";
import { FINISHED_TURN_STATUSES } from "./types.js";

export type TimelineItem =
  | { kind: "user"; key: string; text: string; messageId: string | null }
  | { kind: "message"; key: string; text: string; messageId: string | null }
  | { kind: "thought"; key: string; text: string; messageId: string | null }
  | { kind: "tool"; key: string; tool: ToolCallState }
  | { kind: "plan"; key: string; entries: PlanEntry[] }
  | { kind: "mode"; key: string; modeId: string }
  | { kind: "permission"; key: string; permission: Permission }
  | { kind: "stderr"; key: string; lines: string[] }
  | { kind: "error"; key: string; code: string | null; message: string }
  | { kind: "update"; key: string; updateType: string; update: AcpUpdate };

export type TimelineItemKind = TimelineItem["kind"];

export interface TimelineTurn {
  /** 轮次 ID；和任何轮次都无关的事件放在 ID 为空字符串的「会话」轮里。 */
  id: string;
  index: number | null;
  prompt: string | null;
  status: string | null;
  stopReason: string | null;
  error: ErrorInfo | null;
  /** 执行器报告的用量（原样） */
  usage: unknown;
  resultText: string | null;
  createdAt: string | null;
  startedAt: string | null;
  finishedAt: string | null;
  items: TimelineItem[];
}

export interface Timeline {
  /** 已处理的最大 seq，用来去重和续传。 */
  lastSeq: number;
  /** 按 index 排列的轮次。 */
  turns: TimelineTurn[];
  /** 待审批项：`permission.requested` 时出现，`permission.resolved` 时消失。 */
  pending: Permission[];
  /** 最新一次 plan。 */
  plan: PlanEntry[] | null;
  currentModeId: string | null;
  usage: UsageInfo | null;
  configOptions: unknown[] | null;
  availableCommands: unknown[] | null;
  title: string | null;
  sessionStatus: string | null;
  /** 最近一次让会话变为 failed 或 detached 的错误 */
  lastError: ErrorInfo | null;
}

/** 一个 stderr 条目最多保留的行数，超出时丢弃最早的。 */
export const MAX_STDERR_LINES = 200;

export function emptyTimeline(): Timeline {
  return {
    lastSeq: 0,
    turns: [],
    pending: [],
    plan: null,
    currentModeId: null,
    usage: null,
    configOptions: null,
    availableCommands: null,
    title: null,
    sessionStatus: null,
    lastError: null,
  };
}

/** 用 `GET /api/sessions/{id}` 的结果预置时间线：轮次的指令和状态、待审批项。之后再应用事件。 */
export function seedTimeline(detail: {
  session?: Session | null;
  turns?: readonly Turn[] | null;
  pending_permissions?: readonly Permission[] | null;
}): Timeline {
  const timeline = emptyTimeline();
  if (detail.session) {
    timeline.sessionStatus = detail.session.status;
    timeline.title = detail.session.title;
    timeline.lastError = detail.session.last_error;
  }
  timeline.turns = [...(detail.turns ?? [])]
    .sort((a, b) => a.index - b.index)
    .map((turn) => ({
      id: turn.id,
      index: turn.index,
      prompt: turn.prompt,
      status: turn.status,
      stopReason: turn.stop_reason,
      error: turn.error,
      usage: turn.usage,
      resultText: turn.result_text,
      createdAt: turn.created_at,
      startedAt: turn.started_at,
      finishedAt: turn.finished_at,
      items: [],
    }));
  timeline.pending = (detail.pending_permissions ?? []).filter((p) => p.status === "pending");
  return timeline;
}

export function applyEvent(timeline: Timeline, event: Event): Timeline {
  return applyEvents(timeline, [event]);
}

/** 依次应用一批事件，返回新的时间线；seq 不大于 lastSeq 的事件被忽略。 */
export function applyEvents(timeline: Timeline, events: Iterable<Event>): Timeline {
  let draft: Draft | undefined;
  for (const event of events) {
    if (!(event.seq > (draft?.t ?? timeline).lastSeq)) continue;
    draft ??= new Draft(timeline);
    draft.apply(event);
    draft.t.lastSeq = event.seq;
  }
  // 没有新事件时返回原对象
  return draft ? draft.finish() : timeline;
}

export function buildTimeline(events: Iterable<Event>, seed?: Timeline): Timeline {
  return applyEvents(seed ?? emptyTimeline(), events);
}

/** 轮次是否还没结束（排队、运行中或等待审批）。 */
export function isTurnActive(turn: Pick<TimelineTurn, "status">): boolean {
  return turn.status !== null && !FINISHED_TURN_STATUSES.has(turn.status);
}

/** 时间线里最后一个还没结束的轮次。 */
export function activeTurn(timeline: Timeline): TimelineTurn | undefined {
  for (let i = timeline.turns.length - 1; i >= 0; i--) {
    const turn = timeline.turns[i]!;
    if (turn.id && isTurnActive(turn)) return turn;
  }
  return undefined;
}

/** 轮次里全部消息片段拼接后的文本（等同于服务层的 result_text）。 */
export function turnMessageText(turn: TimelineTurn): string {
  return turn.items
    .filter((item): item is Extract<TimelineItem, { kind: "message" }> => item.kind === "message")
    .map((item) => item.text)
    .join("");
}

/** 审批项对应的工具调用（tool_call 字段），整理成与时间线里相同的结构。 */
export function permissionToolCall(permission: Pick<Permission, "tool_call">): ToolCallState {
  return mergeTool(undefined, (permission.tool_call ?? {}) as Record<string, unknown>);
}

// ---------------------------------------------------------------------------

/** 一批事件的修改都在 Draft 上进行：时间线、轮次、条目数组都只在第一次修改时复制一次。 */
class Draft {
  readonly t: Timeline;
  private turnsCopied = false;
  private readonly ownedTurns = new Set<TimelineTurn>();
  private needsSort = false;

  constructor(base: Timeline) {
    this.t = { ...base };
  }

  finish(): Timeline {
    if (this.needsSort) {
      this.t.turns.sort(compareTurns);
    }
    return this.t;
  }

  apply(event: Event): void {
    const data = asRecord(event.data);
    switch (event.type) {
      case "session.created":
      case "session.status":
        this.sessionInfo(data);
        break;
      case "turn.queued":
      case "turn.started":
      case "turn.finished":
        this.turnEvent(event, data);
        break;
      case "permission.requested":
        this.permissionRequested(event, permissionOf(data));
        break;
      case "permission.resolved":
        this.permissionResolved(event, permissionOf(data));
        break;
      case "agent.update":
        this.agentUpdate(event, updateOf(data));
        break;
      case "agent.stderr":
        this.stderr(event, stderrLines(event.data));
        break;
      case "error":
        this.error(event, data);
        break;
      default:
        break; // 未知的事件类型：只推进 seq
    }
  }

  // --- 会话 ---------------------------------------------------------------

  private sessionInfo(data: Record<string, unknown>): void {
    const session = isRecord(data.session) ? data.session : data;
    if (typeof session.status === "string") this.t.sessionStatus = session.status;
    if ("last_error" in session) this.t.lastError = turnError(session.last_error);
    if (typeof session.title === "string") this.t.title = session.title;
  }

  // --- 轮次 ---------------------------------------------------------------

  private turnEvent(event: Event, data: Record<string, unknown>): void {
    const source = isRecord(data.turn) ? data.turn : data;
    const turnId = event.turn_id ?? str(source.id);
    if (!turnId) return;
    const turn = this.turn(turnId);
    const index = num(source.index);
    if (index !== null && turn.index !== index) {
      turn.index = index;
      this.needsSort = true;
    }
    const prompt = str(source.prompt);
    if (prompt !== null) turn.prompt = prompt;
    if (typeof source.created_at === "string") turn.createdAt = source.created_at;
    // 结束是终态：回放较早的 queued、started 不会让已结束的轮次（包括预置的状态）倒退
    const finished = isFinished(turn.status);
    if (event.type === "turn.queued") {
      if (!finished) turn.status = str(source.status) ?? "queued";
      turn.createdAt ??= event.created_at;
    } else if (event.type === "turn.started") {
      if (!finished) turn.status = str(source.status) ?? "running";
      turn.startedAt = str(source.started_at) ?? event.created_at;
    } else {
      turn.status = str(source.status) ?? "succeeded";
      turn.finishedAt = str(source.finished_at) ?? event.created_at;
      if ("stop_reason" in source) turn.stopReason = str(source.stop_reason);
      if ("usage" in source) turn.usage = source.usage ?? null;
      if ("error" in source) turn.error = turnError(source.error);
      if (typeof source.result_text === "string") turn.resultText = source.result_text;
      // 轮次结束后，它的审批项已经无法处理
      this.removePending((p) => p.turn_id === turnId);
    }
  }

  // --- 审批 ---------------------------------------------------------------

  private permissionRequested(event: Event, permission: Permission | null): void {
    if (!permission) return;
    if (permission.status && permission.status !== "pending") {
      this.permissionResolved(event, permission);
      return;
    }
    const turnId = event.turn_id ?? permission.turn_id;
    const turn = turnId ? this.turn(turnId) : undefined;
    // 已结束的轮次不会再有待审批项（例如服务重启后被标为 interrupted）
    if (turn && isFinished(turn.status)) return;
    if (!this.t.pending.some((p) => p.id === permission.id)) {
      this.t.pending = [...this.t.pending, permission];
    }
    if (turn && (turn.status === null || turn.status === "running")) turn.status = "awaiting_approval";
  }

  private permissionResolved(event: Event, permission: Permission | null): void {
    if (!permission) return;
    this.removePending((p) => p.id === permission.id);
    const turnId = event.turn_id ?? permission.turn_id ?? null;
    const turn = this.turnFor(turnId);
    const key = `permission-${permission.id}`;
    const at = turn.items.findIndex((item) => item.key === key);
    const item: TimelineItem = { kind: "permission", key, permission };
    if (at >= 0) turn.items[at] = item;
    else turn.items.push(item);
    if (turn.status === "awaiting_approval" && !this.t.pending.some((p) => p.turn_id === turn.id)) {
      turn.status = "running";
    }
  }

  // --- 执行器的 session/update ----------------------------------------------

  private agentUpdate(event: Event, update: AcpUpdate | null): void {
    if (!update) return;
    const turn = this.turnFor(event.turn_id);
    switch (update.sessionUpdate) {
      case "agent_message_chunk":
        this.chunk(turn, "message", event.seq, update);
        break;
      case "agent_thought_chunk":
        this.chunk(turn, "thought", event.seq, update);
        break;
      case "user_message_chunk":
        this.chunk(turn, "user", event.seq, update);
        break;
      case "tool_call":
      case "tool_call_update":
        this.toolCall(turn, update);
        break;
      case "plan": {
        const entries = Array.isArray(update.entries) ? (update.entries as PlanEntry[]) : [];
        this.t.plan = entries;
        const at = turn.items.findIndex((item) => item.kind === "plan");
        if (at >= 0) turn.items[at] = { kind: "plan", key: turn.items[at]!.key, entries };
        else turn.items.push({ kind: "plan", key: `plan-${event.seq}`, entries });
        break;
      }
      case "current_mode_update": {
        const modeId = str(update.currentModeId) ?? str(update.modeId);
        if (!modeId) break;
        this.t.currentModeId = modeId;
        const last = turn.items.at(-1);
        if (last?.kind === "mode") turn.items[turn.items.length - 1] = { ...last, modeId };
        else turn.items.push({ kind: "mode", key: `mode-${event.seq}`, modeId });
        break;
      }
      case "usage_update": {
        const used = num(update.used);
        const size = num(update.size);
        if (used !== null && size !== null) {
          this.t.usage = { used, size, cost: isRecord(update.cost) ? (update.cost as UsageInfo["cost"]) : null };
        }
        break;
      }
      case "config_option_update":
        if (Array.isArray(update.configOptions)) this.t.configOptions = update.configOptions;
        break;
      case "available_commands_update":
        if (Array.isArray(update.availableCommands)) this.t.availableCommands = update.availableCommands;
        break;
      case "session_info_update":
        if (typeof update.title === "string" || update.title === null) this.t.title = update.title;
        break;
      default:
        turn.items.push({
          kind: "update",
          key: `update-${event.seq}`,
          updateType: String(update.sessionUpdate),
          update,
        });
    }
  }

  private chunk(turn: TimelineTurn, kind: "message" | "thought" | "user", seq: number, update: AcpUpdate): void {
    const text = contentText(update.content as ContentBlock | undefined);
    if (!text) return;
    const messageId = str(update.messageId);
    const lastIndex = turn.items.length - 1;
    const last = turn.items[lastIndex];
    if (last && last.kind === kind && last.messageId === messageId) {
      turn.items[lastIndex] = { ...last, text: last.text + text };
      return;
    }
    turn.items.push({ kind, key: `${kind}-${seq}`, text, messageId });
  }

  private toolCall(turn: TimelineTurn, update: AcpUpdate): void {
    const toolCallId = str(update.toolCallId);
    if (!toolCallId) return;
    const key = `tool-${toolCallId}`;
    // 同一个工具调用的更新可能落在后面的事件里，先在当前轮次找，再从后往前找其他轮次
    let owner: TimelineTurn | undefined = turn.items.some((item) => item.key === key) ? turn : undefined;
    if (!owner) {
      for (let i = this.t.turns.length - 1; i >= 0; i--) {
        const candidate = this.t.turns[i]!;
        if (candidate !== turn && candidate.items.some((item) => item.key === key)) {
          owner = this.own(candidate);
          break;
        }
      }
    }
    if (!owner) {
      turn.items.push({ kind: "tool", key, tool: mergeTool(undefined, update) });
      return;
    }
    const at = owner.items.findIndex((item) => item.key === key);
    const existing = owner.items[at]!;
    if (existing.kind === "tool") {
      owner.items[at] = { kind: "tool", key, tool: mergeTool(existing.tool, update) };
    }
  }

  // --- stderr 和错误 --------------------------------------------------------

  private stderr(event: Event, lines: string[]): void {
    if (lines.length === 0) return;
    const turn = this.turnFor(event.turn_id);
    const lastIndex = turn.items.length - 1;
    const last = turn.items[lastIndex];
    if (last?.kind === "stderr") {
      turn.items[lastIndex] = { ...last, lines: [...last.lines, ...lines].slice(-MAX_STDERR_LINES) };
    } else {
      turn.items.push({ kind: "stderr", key: `stderr-${event.seq}`, lines: lines.slice(-MAX_STDERR_LINES) });
    }
  }

  private error(event: Event, data: Record<string, unknown>): void {
    const turn = this.turnFor(event.turn_id);
    const source = isRecord(data.error) ? data.error : data;
    const message = str(source.message) ?? str(source.detail) ?? JSON.stringify(event.data);
    turn.items.push({ kind: "error", key: `error-${event.seq}`, code: str(source.code), message });
  }

  // --- 复制与查找 -------------------------------------------------------------

  private removePending(match: (permission: Permission) => boolean): void {
    if (this.t.pending.some(match)) this.t.pending = this.t.pending.filter((p) => !match(p));
  }

  private turns(): TimelineTurn[] {
    if (!this.turnsCopied) {
      this.t.turns = [...this.t.turns];
      this.turnsCopied = true;
    }
    return this.t.turns;
  }

  /** 返回可修改的轮次：本批次里第一次修改时复制轮次和它的条目数组。 */
  private own(turn: TimelineTurn): TimelineTurn {
    if (this.ownedTurns.has(turn)) return turn;
    const turns = this.turns();
    const copy: TimelineTurn = { ...turn, items: [...turn.items] };
    turns[turns.indexOf(turn)] = copy;
    this.ownedTurns.add(copy);
    return copy;
  }

  /** 按 ID 取轮次，没有时创建。 */
  private turn(id: string): TimelineTurn {
    for (let i = this.t.turns.length - 1; i >= 0; i--) {
      const turn = this.t.turns[i]!;
      if (turn.id === id) return this.own(turn);
    }
    const turn: TimelineTurn = {
      id,
      index: null,
      prompt: null,
      status: null,
      stopReason: null,
      error: null,
      usage: null,
      resultText: null,
      createdAt: null,
      startedAt: null,
      finishedAt: null,
      items: [],
    };
    this.turns().push(turn);
    this.ownedTurns.add(turn);
    if (id) this.needsSort = true;
    return turn;
  }

  /** 事件所属的轮次：有 turn_id 时按 ID；没有时放进最后一个轮次，一个都没有时放进「会话」轮。 */
  private turnFor(turnId: string | null | undefined): TimelineTurn {
    if (turnId) return this.turn(turnId);
    const last = this.t.turns.at(-1);
    return last ? this.own(last) : this.turn("");
  }
}

function isFinished(status: string | null): boolean {
  return status !== null && FINISHED_TURN_STATUSES.has(status);
}

function compareTurns(a: TimelineTurn, b: TimelineTurn): number {
  // 「会话」轮在最前；有 index 的按 index；没有 index 的排在后面并保持出现顺序（sort 是稳定的）
  const ka = a.id === "" ? -Infinity : (a.index ?? Infinity);
  const kb = b.id === "" ? -Infinity : (b.index ?? Infinity);
  return ka === kb ? 0 : ka < kb ? -1 : 1;
}

/** 把 tool_call 或 tool_call_update 合并到已有状态上：给出的字段覆盖旧值，null 和缺省表示不变。 */
function mergeTool(previous: ToolCallState | undefined, update: Record<string, unknown>): ToolCallState {
  const base: ToolCallState = previous ?? {
    toolCallId: str(update.toolCallId) ?? "",
    title: "",
    name: null,
    kind: "other",
    status: "pending",
    content: [],
    locations: [],
    rawInput: undefined,
    rawOutput: undefined,
  };
  const next: ToolCallState = { ...base };
  if (typeof update.title === "string") next.title = update.title;
  if (typeof update.name === "string") next.name = update.name;
  if (typeof update.kind === "string") next.kind = update.kind;
  if (typeof update.status === "string") next.status = update.status;
  if (Array.isArray(update.content)) next.content = update.content as ToolCallContent[];
  if (Array.isArray(update.locations)) next.locations = update.locations as ToolCallLocation[];
  if (update.rawInput !== undefined && update.rawInput !== null) next.rawInput = update.rawInput;
  if (update.rawOutput !== undefined && update.rawOutput !== null) next.rawOutput = update.rawOutput;
  if (!next.title) next.title = next.name ?? next.toolCallId;
  return next;
}

function permissionOf(data: Record<string, unknown>): Permission | null {
  const source = isRecord(data.permission) ? data.permission : data;
  if (typeof source.id !== "string") return null;
  const permission = source as unknown as Permission;
  return {
    ...permission,
    options: Array.isArray(permission.options) ? permission.options : [],
    tool_call: isRecord(permission.tool_call) ? permission.tool_call : {},
  };
}

function updateOf(data: Record<string, unknown>): AcpUpdate | null {
  if (typeof data.sessionUpdate === "string") return data as AcpUpdate;
  if (isRecord(data.update) && typeof data.update.sessionUpdate === "string") return data.update as AcpUpdate;
  return null;
}

/** agent.stderr 的 data 是 `{line, dropped?}`；也接受纯文本和 `{lines}`。 */
function stderrLines(data: unknown): string[] {
  let text: string;
  const lines: string[] = [];
  if (typeof data === "string") text = data;
  else if (isRecord(data)) {
    const dropped = num(data.dropped);
    if (dropped) lines.push(`…（限速略去 ${dropped} 行）`);
    if (Array.isArray(data.lines)) return [...lines, ...data.lines.map(String)];
    text = str(data.line) ?? str(data.text) ?? str(data.message) ?? "";
  } else return [];
  if (text === "" && lines.length > 0) return lines;
  return [...lines, ...text.replace(/\n$/, "").split("\n")];
}

function turnError(value: unknown): ErrorInfo | null {
  if (!isRecord(value)) return typeof value === "string" ? { code: "error", message: value } : null;
  return { code: str(value.code) ?? "error", message: str(value.message) ?? str(value.detail) ?? "" };
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function asRecord(value: unknown): Record<string, unknown> {
  return isRecord(value) ? value : {};
}

function str(value: unknown): string | null {
  return typeof value === "string" ? value : null;
}

function num(value: unknown): number | null {
  return typeof value === "number" && Number.isFinite(value) ? value : null;
}

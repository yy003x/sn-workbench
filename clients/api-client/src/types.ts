/**
 * API 对象的类型。其他模块和交互层的各个界面都只从这里取类型。
 *
 * 全部来自 `make gen` 生成的 `schema.d.ts`（`components["schemas"]`），不手写字段。
 * 只有两处补充：
 * - 生成类型里可以为 null 的对象（`ErrorInfo`、`AgentCapabilities`），这里导出去掉 null 的版本，
 *   字段本身（`Session.last_error`、`Turn.error`、`Agent.capabilities`）仍然可以为 null；
 * - 事件的 `data` 在 OpenAPI 里是任意值，`StreamEnvelope` 和 `StderrLine` 按服务层的结构写出。
 */
import type { components } from "./schema.js";

type Schemas = components["schemas"];

export type Health = Schemas["Health"];
export type Config = Schemas["Config"];
export type ConfigLimits = Schemas["ConfigLimits"];
export type ConfigListen = Schemas["ConfigListen"];
export type ConfigPolicy = Schemas["ConfigPolicy"];
export type ConfigAgentEnv = Schemas["ConfigAgentEnv"];
export type DirListing = Schemas["DirListing"];
export type DirEntry = Schemas["DirEntry"];
export type AuthCode = Schemas["AuthCode"];
export type Problem = Schemas["Problem"];
export type ProblemDetail = Schemas["ProblemDetail"];

export type Agent = Schemas["Agent"];
export type AgentList = Schemas["AgentList"];
/** 探测到的能力。`Agent.capabilities` 在还没有成功探测时为 null。 */
export type AgentCapabilities = NonNullable<Schemas["AgentCapabilities"]>;
export type PromptCapabilities = Schemas["PromptCapabilities"];
export type ConfigOption = Schemas["ConfigOption"];
export type ConfigOptionValue = Schemas["ConfigOptionValue"];
export type NativeMode = Schemas["NativeMode"];

export type Session = Schemas["Session"];
export type SessionList = Schemas["SessionList"];
export type SessionDetail = Schemas["SessionDetail"];
export type SessionCreated = Schemas["SessionCreated"];
export type Turn = Schemas["Turn"];
export type TurnResult = Schemas["TurnResult"];
export type Event = Schemas["Event"];
export type EventPage = Schemas["EventPage"];
export type Permission = Schemas["Permission"];
export type PermissionOption = Schemas["PermissionOption"];
/** 错误码和说明。`Session.last_error`、`Turn.error` 没有错误时为 null。 */
export type ErrorInfo = NonNullable<Schemas["ErrorInfo"]>;

export type CreateSessionRequest = Schemas["CreateSessionRequest"];
export type CreateTurnRequest = Schemas["CreateTurnRequest"];
export type PatchSessionRequest = Schemas["PatchSessionRequest"];
export type CancelRequest = Schemas["CancelRequest"];
export type CancelResult = Schemas["CancelResult"];
export type DecisionRequest = Schemas["DecisionRequest"];

/** 权限档。 */
export type Tier = Session["mode"];
/** 会话状态（§6）。 */
export type SessionStatus = Session["status"];
/** 轮次状态（§6）。 */
export type TurnStatus = Turn["status"];
/** 审批状态。 */
export type PermissionStatus = Permission["status"];
/** 审批由谁决定。 */
export type DecidedBy = NonNullable<Permission["decided_by"]>;

/** `?stream=1` 开头的 `session` 事件和结束时 `end` 事件的 data。 */
export interface StreamEnvelope {
  session: Session;
  turn: Turn;
}

/** `agent.stderr` 事件的 data。 */
export interface StderrLine {
  /** 一行 stderr（已脱敏，最多 2 KB） */
  line: string;
  /** 因为限速，在这一行之前被略去的行数 */
  dropped?: number;
}

/** 服务层的四个权限档，按从严到宽排列。 */
export const TIERS: readonly Tier[] = ["read-only", "workspace-write", "ask", "full-access"];

/** 会话状态（§6）。 */
export const SESSION_STATUSES: readonly SessionStatus[] = ["starting", "ready", "busy", "detached", "failed", "closed"];

/** 轮次状态（§6）。 */
export const TURN_STATUSES: readonly TurnStatus[] = [
  "queued",
  "running",
  "awaiting_approval",
  "succeeded",
  "failed",
  "canceled",
  "interrupted",
];

/** 轮次已经结束的状态。 */
export const FINISHED_TURN_STATUSES: ReadonlySet<string> = new Set<TurnStatus>([
  "succeeded",
  "failed",
  "canceled",
  "interrupted",
]);

/** 服务层的事件类型（§8）。`session`、`end` 和 `ping` 只出现在 SSE 里。 */
export const EVENT_TYPES = [
  "session.created",
  "session.status",
  "turn.queued",
  "turn.started",
  "turn.finished",
  "permission.requested",
  "permission.resolved",
  "agent.update",
  "agent.stderr",
  "error",
] as const;
export type EventType = (typeof EVENT_TYPES)[number];

/**
 * `@snw/api-client` 的通用入口，浏览器和 Node 都能用：API 客户端、浏览器版事件订阅、时间线和类型。
 * 这里不能引入 undici 或任何 Node 内置模块；Node 专用的部分在 `@snw/api-client/node`。
 */
export {
  createWorkbenchClient,
  type ApiPaths,
  type CallOptions,
  type FetchLike,
  type ListEventsParams,
  type ListSessionsParams,
  type RawClient,
  type StartTurnOptions,
  type WorkbenchClient,
  type WorkbenchClientOptions,
} from "./client.js";
export { ApiError, errorMessage, isAbortError, isApiError, isProblem } from "./errors.js";
export {
  eventsUrl,
  STREAM_END,
  STREAM_PING,
  subscribeSessionEvents,
  type BrowserSubscribeOptions,
  type EventSubscription,
  type EventSubscriptionHandlers,
  type EventsUrlOptions,
} from "./events.js";
export {
  activeTurn,
  applyEvent,
  applyEvents,
  buildTimeline,
  emptyTimeline,
  isTurnActive,
  MAX_STDERR_LINES,
  permissionToolCall,
  seedTimeline,
  turnMessageText,
  type Timeline,
  type TimelineItem,
  type TimelineItemKind,
  type TimelineTurn,
} from "./timeline.js";
export {
  contentText,
  type AcpUpdate,
  type ContentBlock,
  type PlanEntry,
  type ToolCallContent,
  type ToolCallLocation,
  type ToolCallState,
  type ToolCallStatus,
  type ToolKind,
  type UsageInfo,
} from "./acp.js";
export * from "./types.js";
export type { components, paths } from "./schema.js";

/** 服务层 HTTP API 的路径前缀。 */
export const apiBasePath = "/api";

/**
 * @snw/agent-kit：用 TypeScript 写 ACP agent 的骨架和辅助函数。
 *
 * ACP SDK 以命名空间 `acp` 整体导出，agent 包只依赖本 kit，
 * 这样 SDK 的版本只在 kit 里锁定，ACP 升级时只改这里。
 * 测试工具在子路径 `@snw/agent-kit/testkit`。
 */
export * as acp from "@agentclientprotocol/sdk";

/** 本 kit 实现的 ACP 协议版本。 */
export const ACP_PROTOCOL_VERSION = 1;

export {
  nodeToWebReadable,
  nodeToWebWritable,
  runStdioAgent,
  tapStream,
  type AgentFactory,
  type RunStdioOptions,
  type StreamTap,
} from "./stdio.js";
export {
  DEFAULT_PERMISSION_OPTIONS,
  promptText,
  requestPermission,
  sendPlan,
  sendText,
  sendThought,
  sendUpdate,
  startToolCall,
  updateToolCall,
  type PermissionDecision,
} from "./updates.js";

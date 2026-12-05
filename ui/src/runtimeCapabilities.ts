import type {
RuntimeCapability,
RuntimeCapabilityState,
RuntimeConfigPayload,
SessionDetail
} from "./types";

export type RuntimeAction =
  | "conversation_submit"
  | "history_read"
  | "task_stop"
  | "session_delete"
  | "interactive_start";

export interface RuntimeActionAvailability {
  state: RuntimeCapabilityState;
  blocked: boolean;
  warning: boolean;
  message: string;
}

const DEFAULT_MESSAGES: Record<RuntimeAction, Record<RuntimeCapabilityState, string>> = {
  conversation_submit: {
    supported: "",
    unknown: "暂时无法确认消息执行能力，请检查后再发送。",
    unsupported: "当前 Runtime 不支持发送消息，请检查 sn-cli Session 能力。"
  },
  history_read: {
    supported: "",
    unknown: "暂时无法确认对话记录读取能力，已有消息可能不完整。",
    unsupported: "当前 Runtime 暂时无法读取对话记录；发送新消息能力不受影响。"
  },
  task_stop: {
    supported: "",
    unknown: "暂时无法确认停止能力，请刷新后再停止任务。",
    unsupported: "当前 Runtime 不支持停止任务。"
  },
  session_delete: {
    supported: "",
    unknown: "暂时无法确认删除能力，请刷新后再移除对话。",
    unsupported: "当前 Runtime 不支持删除对话。"
  },
  interactive_start: {
    supported: "",
    unknown: "暂时无法确认交互任务能力。",
    unsupported: "当前 Runtime 不支持交互任务。"
  }
};

function normalizeCapability(capability?: RuntimeCapability): RuntimeCapabilityState {
  if (
    capability?.state === "supported"
    || capability?.state === "unsupported"
    || capability?.state === "unknown"
  ) {
    return capability.state;
  }
  return "unknown";
}

export function runtimeActionAvailability(
  runtime: RuntimeConfigPayload,
  action: RuntimeAction
): RuntimeActionAvailability {
  const capability = runtime.service?.capabilities?.[action];
  const state = normalizeCapability(capability);
  const message = capability?.message || DEFAULT_MESSAGES[action][state];
  return {
    state,
    blocked: state !== "supported",
    warning: state === "unknown",
    message
  };
}

export function conversationSubmitAvailability(
  runtime: RuntimeConfigPayload,
  selectedProfileReady?: boolean
): RuntimeActionAvailability {
  const capability = runtimeActionAvailability(runtime, "conversation_submit");
  const profileUnavailable = selectedProfileReady === undefined
    ? Boolean(runtime.effective && runtime.effective.profile == null)
    : !selectedProfileReady;
  if (profileUnavailable) {
    return {
      state: capability.state,
      blocked: true,
      warning: false,
      message: "当前选择的执行器不可用，请在“设置与能力”中选择可用 Profile。"
    };
  }
  return capability;
}

export function sessionDeleteAvailability(
  remove: RuntimeActionAvailability,
  stop: RuntimeActionAvailability,
  active: boolean
): RuntimeActionAvailability {
  if (!active || remove.blocked) return remove;
  if (stop.blocked) {
    return {
      state: "unsupported",
      blocked: true,
      warning: false,
      message: `当前任务无法停止，因此暂不能删除对话。${stop.message}`
    };
  }
  if (remove.warning || stop.warning) {
    return {
      state: "unknown",
      blocked: false,
      warning: true,
      message: remove.warning
        ? remove.message
        : `停止能力尚未确认，删除活动对话时会现场探测。${stop.message}`
    };
  }
  return remove;
}

export function requiresStopBeforeDelete(state?: string): boolean {
  return [
    "active",
    "processing",
    "queued",
    "pending",
    "running",
    "submitted",
    "waiting_result",
    "result_pending",
    "paused",
    "blocked",
    "needs_reconciliation"
  ].includes(String(state || ""));
}

export function activeRuntimeRunId(
  session?: Pick<SessionDetail, "active_run" | "runtime_status" | "pending_turns"> | null
): string {
  const direct = String(session?.active_run?.run_id || "").trim();
  if (direct) return direct;
  const runtimeStatus = String(session?.runtime_status?.run_id || "").trim();
  if (runtimeStatus) return runtimeStatus;
  const pending = session?.pending_turns ?? [];
  for (let index = pending.length - 1; index >= 0; index -= 1) {
    const runId = String(pending[index]?.run_id || "").trim();
    if (runId) return runId;
  }
  return "";
}

export function taskStopAvailability(
  capability: RuntimeActionAvailability,
  active: boolean,
  runId: string
): RuntimeActionAvailability {
  if (!active || capability.blocked || runId) return capability;
  return {
    state: "unknown",
    blocked: true,
    warning: false,
    message: "当前任务缺少 Run ID，无法安全定位并停止。请刷新对话后重试。"
  };
}

export function validationMessages(validation?: Record<string, unknown>): string[] {
  if (!validation) return [];
  const messages: string[] = [];
  const append = (value: unknown) => {
    if (value && typeof value === "object" && typeof (value as { message?: unknown }).message === "string") {
      messages.push((value as { message: string }).message);
    }
  };
  append(validation);
  const results = validation.results;
  if (Array.isArray(results)) {
    results.forEach(append);
  } else if (results && typeof results === "object") {
    Object.values(results).forEach(append);
  }
  return Array.from(new Set(messages.filter(Boolean)));
}

export function sessionSubmitBlock(session: SessionDetail | null): string {
  if (session?.interface === "native_tui") return "此会话为 native_tui，不支持 managed 发送；请使用 Runtime 公开控制。";
  const states = [session?.latest_run_state, session?.state, ...(session?.pending_turns || []).map(run => run.state)];
  if (states.some(state => ["paused", "needs_reconciliation", "requires_action"].includes(state || ""))) {
    return "当前任务需要显式处理，工作台不会自动 resume 或重试。";
  }
  return "";
}

import type {
AgentCapability,
AgentOwner,
AgentView,
AppStatePayload,
DegradedSection,
KnowledgePanelPayload,
RuntimeChoice,
RuntimeConfig,
SessionSummary,
SkillInventoryPayload,
WorkbenchSkill
} from "./types";
export type Scope = { project_id?: string; workspace_cwd: string };

export function withScope(path: string, scope: Scope): string {
  const query = new URLSearchParams();
  query.set("workspace_cwd", scope.workspace_cwd);
  if (scope.project_id) query.set("project", scope.project_id);
  return `${path}${path.includes("?") ? "&" : "?"}${query}`;
}

export class ScopeRequests {
  revision = 0;
  controller = new AbortController();
  reset() { this.controller.abort(); this.controller = new AbortController(); this.revision += 1; }
  capture() { return { revision: this.revision, signal: this.controller.signal }; }
  current(token: { revision: number; signal: AbortSignal }) {
    return token.revision === this.revision && !token.signal.aborted;
  }
}

export function isAbort(error: unknown) { return error instanceof Error && error.name === "AbortError"; }

export function laterSequence(previous: string, value: string): boolean {
  return /^[0-9]{1,20}$/.test(value) && BigInt(value) <= 18446744073709551615n
    && BigInt(value) > BigInt(previous || "0");
}

type EventSourceLike = Pick<EventSource, "onopen" | "onmessage" | "onerror" | "close" | "addEventListener" | "removeEventListener">;
export function subscribeRuntime(url: string, callbacks: {
  event: (event: { type: string; sequence: string; run_id?: string }) => void | Promise<void>;
  connection: (ready: boolean) => void;
  closeOnSettled?: boolean;
}, factory: (url: string) => EventSourceLike = (value) => new EventSource(value)) {
  const source = factory(url);
  let last = "0", disposed = false;
  const error = () => { if (!disposed) callbacks.connection(false); };
  source.onopen = () => { if (!disposed) callbacks.connection(true); };
  source.onerror = error; // Native EventSource owns retry/Last-Event-ID. Never close on a transient error.
  source.addEventListener("runtime.error", error);
  source.onmessage = (message) => {
    if (disposed || !laterSequence(last, message.lastEventId)) return;
    let event;
    try { event = JSON.parse(message.data); } catch { error(); return; }
    if (event.sequence !== message.lastEventId) { error(); return; }
    last = message.lastEventId;
    Promise.resolve().then(() => callbacks.event(event)).then(() => {
      if (callbacks.closeOnSettled && event.type === "run.settled") close();
    }).catch(error);
  };
  function close() {
    if (disposed) return;
    disposed = true;
    source.onopen = null; source.onmessage = null; source.onerror = null;
    source.removeEventListener("runtime.error", error);
    source.close();
  }
  return close;
}

export function appendRuns<T extends { run_id: string }>(current: T[], page: T[]): T[] {
  const seen = new Set(current.map(item => item.run_id));
  return [...current, ...page.filter(item => !seen.has(item.run_id) && !!seen.add(item.run_id))];
}

export function buildFallbackAgent(
  choices: RuntimeChoice[],
  config: RuntimeConfig,
  inventory: SkillInventoryPayload | null,
  projectId: string
): AgentView {
  return {
    id: "workbench",
    name: "Workbench 助手",
    mode: "automatic",
    status: "ok",
    active_owner: null,
    execution: selectedExecution(choices, config.chat_profile),
    capabilities: filterSkills(inventory?.skills ?? [], projectId).map(skillCapability)
  };
}

export function selectedExecution(choices: RuntimeChoice[], profile?: string) {
  const choice = choices.find((item) => item.id === profile);
  if (!choice) return null;
  return {
    id: choice.id,
    kind: choice.kind,
    label: choice.label || "默认执行器",
    ready: choice.ready,
    model: choice.model || "",
    driver: choice.driver || ""
  };
}

export function normalizeExecution(execution?: AgentView["execution"] | null) {
  if (!execution) return null;
  const selected = execution.selected_profile;
  if (!selected) return execution;
  return {
    ...execution,
    id: selected.id,
    kind: selected.kind,
    label: selected.label || "默认执行器",
    ready: selected.ready,
    model: selected.model || "",
    driver: selected.driver || ""
  };
}

export function skillCapability(skill: WorkbenchSkill): AgentCapability {
  return {
    id: skill.name,
    name: skill.name,
    display_name: skill.display_name,
    short_description: skill.short_description || skill.description,
    ready: skill.source_exists
  };
}

export function filterSkills(skills: WorkbenchSkill[], projectId: string) {
  return skills.filter((skill) => {
    if (skill.surface === "retired" || skill.enabled === false || skill.source_exists === false || skill.explicit_user === "deny") {
      return false;
    }
    if (skill.scope === "project") {
      return skill.project === projectId;
    }
    return skill.scope === "public" || skill.scope === "workbench";
  });
}

export function normalizeOwner(owner?: AgentOwner | string | null): AgentOwner {
  if (!owner) return {};
  return typeof owner === "string" ? { name: owner, label: owner } : owner;
}

export function activeOwnerLabel(owner?: AgentOwner | string | null) {
  const value = normalizeOwner(owner);
  return value.label || value.display_name || value.name || value.skill || value.skill_id || "Workbench 助手";
}

export function normalizeDegraded(value: AppStatePayload["degraded_sections"]) {
  if (Array.isArray(value)) return value;
  if (value && typeof value === "object") {
    return Object.entries(value).map(([section, detail]) => ({
      section,
      message: typeof detail === "string" ? detail : ""
    }));
  }
  return [];
}

export function degradedLabel(section: DegradedSection | string) {
  const value = typeof section === "string"
    ? section
    : section.label || section.section || section.id || section.message || "辅助信息";
  const labels: Record<string, string> = {
    sessions: "对话记录",
    runtime_config: "执行配置",
    runtime_runs: "任务状态",
    agent: "助手信息",
    capabilities: "能力列表",
    execution: "执行器信息"
  };
  return labels[value] || value;
}

export function isActiveState(state?: string) {
  return ["active", "processing", "queued", "pending", "running", "submitted", "waiting_result", "result_pending"].includes(state || "");
}

export function sessionStatusLabel(session: SessionSummary) {
  const state = session.active_run?.state || session.latest_run_state || session.state || "";
  if (isActiveState(state)) return "处理中";
  if (["failed", "cancelled", "stopped"].includes(state)) return "未完成";
  if (["paused", "blocked", "needs_reconciliation"].includes(state)) return "待处理";
  return "已更新";
}

export function taskStateLabel(state?: string) {
  if (isActiveState(state)) return state === "queued" ? "等待处理" : "处理中";
  if (state === "completed" || state === "done" || state === "success") return "已完成";
  if (state === "failed") return "执行失败";
  if (state === "cancelled" || state === "stopped") return "已停止";
  if (state === "paused" || state === "blocked" || state === "needs_reconciliation") return "等待你处理";
  return "等待任务";
}

export function taskStateDescription(state?: string) {
  if (isActiveState(state)) return "Workbench 正在完成你的任务。";
  if (state === "completed" || state === "done") return "最近一次任务已经完成。";
  if (state === "failed") return "任务没有完成，可查看错误后重试。";
  return "发送消息后，这里会显示处理进度。";
}

export function agentStatusLabel(status?: string) {
  if (!status || ["ok", "ready", "idle"].includes(status)) return "可用";
  if (["running", "working"].includes(status)) return "工作中";
  if (["degraded", "warn"].includes(status)) return "部分可用";
  return status;
}

export function healthStatusLabel(status?: string) {
  if (status === "ok") return "正常";
  if (status === "warn") return "提醒";
  if (status === "missing") return "缺失";
  return status || "未知";
}

export function taskStatusLabel(status?: string) {
  if (status === "ok" || status === "enabled") return "已启用";
  if (status === "disabled") return "未启用";
  if (status === "warn") return "需关注";
  return status || "状态未知";
}

export function relativeTime(value?: string) {
  if (!value) return "最近";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "最近";
  const seconds = Math.floor((Date.now() - date.getTime()) / 1000);
  if (seconds < 60) return "刚刚";
  if (seconds < 3600) return `${Math.floor(seconds / 60)} 分钟前`;
  if (seconds < 86400) return `${Math.floor(seconds / 3600)} 小时前`;
  if (seconds < 604800) return `${Math.floor(seconds / 86400)} 天前`;
  return new Intl.DateTimeFormat("zh-CN", { month: "numeric", day: "numeric" }).format(date);
}

export function formatTime(value?: string) {
  if (!value) return "";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return "";
  return new Intl.DateTimeFormat("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false }).format(date);
}

export function createOpaqueHex() {
  if (globalThis.crypto?.getRandomValues) {
    const bytes = globalThis.crypto.getRandomValues(new Uint8Array(16));
    return Array.from(bytes, (value) => value.toString(16).padStart(2, "0")).join("");
  }
  return `${Date.now().toString(16)}${Math.random().toString(16).slice(2)}`
    .padEnd(32, "0")
    .slice(0, 32);
}

export function createSessionId() {
  return `session_${createOpaqueHex()}`;
}

export function createRequestId() {
  return `request_${createOpaqueHex()}`;
}

export function friendlyError(error: unknown) {
  const message = error instanceof Error ? error.message : String(error);
  if (/Failed to fetch|NetworkError/i.test(message)) return "暂时无法连接本地服务，请确认服务已启动后重试。";
  if (/queued|worker/i.test(message)) return "任务执行服务尚未就绪，请稍后重试。";
  if (/timeout/i.test(message)) return "等待响应超时，任务可能仍在后台处理。";
  if (/sn-cli|machine schema|machine contract|unknown command|invalid JSON/i.test(message)) return "本地任务服务暂不可用，请刷新服务后重试。";
  return message || "操作没有完成，请稍后重试。";
}

export function compactDuration(seconds: number) {
  const value = Math.max(0, Math.round(seconds));
  if (value < 60) return `${value} 秒`;
  if (value < 3600) return `${Math.floor(value / 60)} 分`;
  return `${Math.floor(value / 3600)} 时 ${Math.floor((value % 3600) / 60)} 分`;
}

export function compactNumber(value?: number) {
  if (value == null) return "—";
  return new Intl.NumberFormat("zh-CN", { notation: value >= 10000 ? "compact" : "standard", maximumFractionDigits: 1 }).format(value);
}

export function contextPercent(used?: number, total?: number) {
  if (!used || !total) return 0;
  return Math.min(100, Math.max(0, Math.round((used / total) * 100)));
}

export function contextSummary(used?: number, total?: number, compacted?: boolean) {
  if (!used || !total) return compacted ? "历史消息已自动整理，以保留关键信息。" : "上下文容量暂未提供。";
  return `已使用约 ${contextPercent(used, total)}%${compacted ? "，较早内容已自动整理" : ""}。`;
}

export function displayFileName(path?: string) {
  if (!path) return "文件";
  return path.split("/").filter(Boolean).pop() || "文件";
}

export function cleanSuggestion(prompt: string) {
  return prompt.replace(/^使用\s+\$[^\s]+\s*/, "").replace(/[。！]\s*$/, "").slice(0, 68);
}

export function choiceLabel(choice: RuntimeChoice) {
  return choice.label || choice.id;
}

export function runtimeChoiceAvailable(choice: RuntimeChoice) {
  return choice.ready_for_web !== false && choice.ready !== false;
}

export function knowledgeFileCount(knowledge: KnowledgePanelPayload | null) {
  const total = (knowledge?.buckets ?? []).reduce((sum, bucket) => sum + Number(bucket.files || 0), 0);
  return total ? compactNumber(total) : "—";
}

export function knowledgeBucketLabel(path: string) {
  const name = path.split("/").filter(Boolean).pop() || "知识";
  const labels: Record<string, string> = { inbox: "待整理", mirror: "同步资料", domains: "领域知识", index: "检索索引" };
  return labels[name] || "项目资料";
}

export function drawerTitle(drawer: string) {
  if (drawer === "agent") return "Workbench 助手";
  if (drawer === "task") return "本次任务";
  if (drawer === "files") return "任务文件";
  return "设置与能力";
}

export function drawerEyebrow(drawer: string) {
  if (drawer === "agent") return "AGENT";
  if (drawer === "task") return "TASK";
  if (drawer === "files") return "FILES";
  return "WORKBENCH";
}

export async function fetchRunPage<T>(fetchPage: (cursor: string) => Promise<T>, cursor: string, clearCursor: () => void) {
  try { return { page: await fetchPage(cursor), reset: false }; }
  catch (error) {
    if (!cursor || !(error instanceof Error) || !("status" in error) || error.status !== 404) throw error;
    clearCursor();
    return { page: await fetchPage(""), reset: true };
  }
}

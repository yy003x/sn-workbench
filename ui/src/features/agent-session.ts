import { onScopeDispose, ref, shallowRef } from "vue";
import type { CenterHost } from "../host.ts";
import { centerPages } from "../../web-routes.ts";
import { CenterResponseError, isObject, readCenter } from "../services/center-client.ts";

// 对话页状态：会话在中心后台执行，页面按修订号增量拉取条目，刷新或断线后从记录恢复。
export type ProfileId = "orchestrator" | "solver";
export type AgentItem = {
  id: string; rev: number; at: string; kind: "user" | "assistant" | "tool" | "decision" | "notice" | "artifact";
  text?: string; requestId?: string; level?: "info" | "error";
  callId?: string; name?: string; args?: unknown; target?: string; readOnly?: boolean; summary?: string;
  status?: string; progress?: string; result?: string; note?: string;
  question?: string; options?: string[]; answer?: string;
  revision?: number; by?: "agent" | "user";
};
export type Artifact = { revision: number; value: unknown; updatedAt: string; by: "agent" | "user" };
export type SessionSummary = {
  id: string; title: string; createdAt: string; updatedAt: string; state: "idle" | "running" | "waiting" | "interrupted";
  profile: ProfileId; workspace: string | null;
};
export type SessionView = SessionSummary & { rev: number; selectedTaskId: string | null; running: boolean; pendingCallId: string | null };
export type PermissionMode = "ask" | "auto" | "readonly";
export const modeLabels: Record<PermissionMode, string> = { ask: "写操作先询问（默认）", auto: "写操作自动执行（不经确认）", readonly: "只读，拒绝写操作" };
export type AgentSettings = { permissions: { mode: PermissionMode; allow: string[]; ask: string[]; deny: string[] }; readRoots: string[] };
export type AgentInfo = {
  settings: AgentSettings; modes: PermissionMode[];
  model: { configured: boolean; name: string | null; error: string | null };
  profiles: Array<{ id: ProfileId; label: string }>;
  workspaces: Array<{ name: string; running: boolean; root: string | null }>;
};
const POLL_MS = 700;

type DraftSource = { savedId: string } | { release: string };
type SelectedTask = { workspace: string; taskId: string } | null;
export function useAgent(host: CenterHost, onSendAccepted?: (id: string, message: string) => void) {
  const lifetime = new AbortController();
  const sessions = ref<SessionSummary[]>([]);
  const session = shallowRef<SessionView | null>(null);
  const items = ref<AgentItem[]>([]);
  const artifacts = shallowRef<Record<string, Artifact>>({});
  const info = shallowRef<AgentInfo | null>(null);
  const error = ref("");
  const busy = ref(false);
  let since = 0, timer: ReturnType<typeof setTimeout> | undefined, generation = 0;
  let pollError = "";
  const pendingSends = new Map<string, { requestId: string; message: string; selectedTask: SelectedTask }>();
  const unknownSend = "消息回执未知，正在核对会话。再次发送原文会核对同一次请求。";
  onScopeDispose(() => { lifetime.abort(); clearTimeout(timer); });

  const call = (operation: string, body: Record<string, unknown> = {}) => readCenter(host, "/api/agent/" + operation, body, lifetime.signal);
  const report = (cause: unknown) => { if (!lifetime.signal.aborted) error.value = cause instanceof Error ? cause.message : String(cause); };

  async function loadInfo() { info.value = await call("info") as AgentInfo; }
  async function loadSessions() {
    const data = await call("sessions");
    if (!Array.isArray(data.sessions)) throw new Error("会话列表无效");
    sessions.value = data.sessions as SessionSummary[];
  }
  async function refresh(id: string, current: number, opening = false) {
    const data = await call("session", { id, since: opening ? 0 : since });
    if (current !== generation) return;
    if (!isObject(data.session) || data.session.id !== id || !Array.isArray(data.items) || !isObject(data.artifacts)) throw new Error("会话记录无效");
    if (opening) {
      since = 0; items.value = []; error.value = "";
      host.navigate(centerPages.chat + "?" + new URLSearchParams({ session: id }) + host.currentUrl().hash, "replace");
    }
    if (typeof data.session.rev === "number" && data.session.rev < since) return;
    for (const item of data.items as AgentItem[]) {
      const index = items.value.findIndex(existing => existing.id === item.id);
      if (index >= 0) items.value[index] = item; else items.value.push(item);
    }
    session.value = data.session as SessionView;
    const pending = pendingSends.get(id);
    if (pending && items.value.some(item => item.kind === "user" && item.requestId === pending.requestId)) {
      pendingSends.delete(id);
      onSendAccepted?.(id, pending.message);
      if (error.value === unknownSend) error.value = "";
    }
    if (error.value === pollError) error.value = "";
    pollError = "";
    artifacts.value = data.artifacts as Record<string, Artifact>;
    since = session.value.rev;
    clearTimeout(timer);
    if (session.value.running) scheduleRefresh(id, current);
    else await loadSessions();
  }
  function scheduleRefresh(id: string, current: number, delay = POLL_MS) {
    if (current !== generation || lifetime.signal.aborted) return;
    clearTimeout(timer);
    timer = setTimeout(() => void refresh(id, current).catch(cause => {
      if (current !== generation || lifetime.signal.aborted) return;
      report(cause); pollError = error.value;
      scheduleRefresh(id, current, Math.min(delay * 2, 10_000));
    }), delay);
  }
  async function open(id: string) {
    clearTimeout(timer);
    const current = ++generation;
    try { await refresh(id, current, true); }
    catch (cause) {
      if (current === generation && session.value?.running) scheduleRefresh(session.value.id, current);
      throw cause;
    }
  }
  async function act(operation: string, body: Record<string, unknown>, failed?: (cause: unknown) => void) {
    const id = session.value?.id, current = generation;
    if (!id || busy.value) return false;
    busy.value = true; error.value = "";
    try {
      const receipt = await call(operation, { id, ...body });
      if (operation === "send" && receipt.accepted !== true) throw new Error("消息回执未知，正在核对会话");
      if (current === generation) await refresh(id, current).catch(cause => { report(cause); pollError = error.value; scheduleRefresh(id, current); });
      return true;
    } catch (cause) {
      if (current === generation) { report(cause); scheduleRefresh(id, current); }
      failed?.(cause);
      return false;
    }
    finally { busy.value = false; }
  }
  // 新会话：返回 ID；Workspace 为 null 时不绑定。
  async function create(profile: ProfileId, workspace: string | null, taskId: string | null, from?: DraftSource) {
    const current = generation;
    const created = await call("create", { profile, workspace, ...(taskId ? { taskId } : {}), ...(from ? { from } : {}) });
    if (current !== generation) return null;
    if (typeof created.id !== "string" || !created.id) throw new Error("中心未返回会话 ID");
    await open(created.id);
    return session.value?.id === created.id ? created.id : null;
  }
  return {
    sessions, session, items, artifacts, info, error, busy,
    // requested 为链接指定的会话；fresh 为 true 时不自动打开最近的会话（链接要求新建）。
    async start(requested: string | null, fresh = false) {
      try {
        await Promise.all([loadInfo(), loadSessions()]);
        const target = requested !== null ? sessions.value.find(item => item.id === requested) : fresh ? undefined : sessions.value[0];
        if (requested !== null && !target) error.value = "链接中的会话不存在、无法读取或已删除。";
        if (target) await open(target.id);
      } catch (cause) { report(cause); }
    },
    open: (id: string) => open(id).catch(report),
    // 只关闭页面上的当前会话，不影响会话在中心的执行。
    close() { clearTimeout(timer); generation++; session.value = null; items.value = []; artifacts.value = {}; },
    async create(profile: ProfileId, workspace: string | null, taskId: string | null = null, from?: DraftSource) {
      try { return await create(profile, workspace, taskId, from); }
      catch (cause) { report(cause); return null; }
    },
    async remove(id: string) {
      if (!host.confirm("删除这个会话的记录？已启动的 Task 和已保存的草稿不受影响。")) return;
      try {
        await call("delete", { id });
        if (session.value?.id === id) { clearTimeout(timer); generation++; session.value = null; items.value = []; artifacts.value = {}; }
        await loadSessions();
      } catch (cause) { report(cause); }
    },
    async send(message: string, selectedTask: SelectedTask) {
      const id = session.value?.id;
      if (!id || busy.value) return false;
      const pending = pendingSends.get(id);
      if (pending && (pending.message.trim() !== message.trim() || pending.selectedTask?.workspace !== selectedTask?.workspace || pending.selectedTask?.taskId !== selectedTask?.taskId)) {
        error.value = "上一条消息的回执仍待核对。请保留原任务并重试原文，或重新打开会话核对记录。";
        scheduleRefresh(id, generation);
        return false;
      }
      const request = pending ?? { requestId: crypto.randomUUID(), message, selectedTask };
      pendingSends.set(id, request);
      const accepted = await act("send", { requestId: request.requestId, message, selectedTask }, cause => {
        if (cause instanceof CenterResponseError && (cause.status === 400 || cause.code === "INTAKE_CLOSED")) pendingSends.delete(id);
        else if (session.value?.id === id && pendingSends.has(id)) error.value = unknownSend;
      });
      if (accepted) pendingSends.delete(id);
      return accepted;
    },
    permit: (callId: string, decision: "allow" | "always" | "deny", note?: string) => act("permit", { callId, decision, ...(note ? { note } : {}) }),
    answer: (callId: string, answer: string) => act("answer", { callId, answer }),
    cancel: () => act("cancel", {}),
    configure: (change: { profile?: ProfileId; workspace?: string | null }) => act("configure", change),
    history: (entries: Array<{ role: "user" | "assistant"; content: string }>) => act("history", { entries }),
    async changeDraft(operation: "draft-save" | "draft-release" | "draft-edit" | "draft-open", body: Record<string, unknown>, id: string) {
      const current = generation;
      await call(operation, { ...body, id });
      if (current === generation && session.value?.id === id) await refresh(id, current);
    },
    // 写入会话产物；修订号冲突等错误抛给调用方处理（例如提示用户的本地修改与 Agent 的修改冲突）。
    async putArtifact(name: string, revision: number | null, value: unknown, id = session.value?.id): Promise<Artifact> {
      const current = generation;
      if (!id) throw new Error("请先选择会话");
      const written = await call("artifact", { id, name, revision, value }) as Artifact;
      if (current === generation && session.value?.id === id) await refresh(id, current);
      return written;
    },
    async saveSettings(settings: AgentSettings) {
      busy.value = true; error.value = "";
      try { info.value = await call("settings", settings) as AgentInfo; return true; }
      catch (cause) { report(cause); return false; }
      finally { busy.value = false; }
    },
    async refreshSession(id: string) { if (session.value?.id === id) await refresh(id, generation); },
    reloadInfo: () => loadInfo().catch(report),
  };
}
export type AgentSessionState = ReturnType<typeof useAgent>;

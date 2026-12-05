import {
Bot,
ChevronRight,
Clock3,
FileText,
Menu,
PanelRight,
Plus,
RefreshCw,
Search,
SendHorizontal,
Settings,
Sparkles,
Trash2,
X
} from "lucide-react";
import { FormEvent,KeyboardEvent,useEffect,useMemo,useRef,useState } from "react";
import { api,apiUrl } from "../api";
import { AgentDrawer } from "../components/AgentDrawer";
import { AssetsDrawer,FilePreview } from "../components/AssetsDrawer";
import { MessageBubble } from "../components/MessageBubble";
import { TaskPanel } from "../components/TaskPanel";
import { WorkspaceSelector } from "../components/WorkspaceSelector";
import {
activeRuntimeRunId,
conversationSubmitAvailability,
requiresStopBeforeDelete,
runtimeActionAvailability,
sessionDeleteAvailability,
sessionSubmitBlock,
taskStopAvailability
} from "../runtimeCapabilities";
import type {
AgentView,
AppStatePayload,
ChatMessage,
DegradedSection,
FilePreviewPayload,
HealthPayload,
KnowledgePanelPayload,
OutputRef,
RuntimeConfig,
RuntimeConfigPayload,
SessionDetail,
SessionSummary,
SkillInventoryPayload,
TaskPanelPayload,
WorkspacePreset,
WorkspaceView
} from "../types";
import { normalizeOutput,statusClass,titleFromMessage } from "../utils";
import { activeOwnerLabel,buildFallbackAgent,choiceLabel,cleanSuggestion,createRequestId,createSessionId,degradedLabel,displayFileName,drawerEyebrow,drawerTitle,filterSkills,friendlyError,isAbort,isActiveState,normalizeDegraded,relativeTime,runtimeChoiceAvailable,ScopeRequests,sessionStatusLabel,subscribeRuntime,withScope } from "../workbenchState";
import { SettingsPanel } from "./SettingsPage";

type DrawerKind = "agent" | "task" | "files" | "settings";
type SendFailure = {
  content: string;
  message: string;
  requestId: string;
  sessionId: string;
};

const DIRECTORY_STORAGE_KEY = "sinan.runtime.directory";
const DEFAULT_PROJECT_ID = "sinan";
const DEFAULT_SUGGESTIONS = [
  "帮我梳理当前项目的进展和待办",
  "检查最近的任务结果并给出下一步建议",
  "查找项目知识并回答我的问题",
  "帮我完成一个开发任务"
];

function withProject(path: string, projectId: string) {
  return `${path}${path.includes("?") ? "&" : "?"}project=${encodeURIComponent(projectId)}`;
}

export function ConversationPage({ active, onScope, project }: { active: boolean; project?: string; onScope: (scope: WorkspaceView | null) => void }) {
  const [activeProject, setActiveProject] = useState<string>(() => project || DEFAULT_PROJECT_ID);
  const [projectSwitching, setProjectSwitching] = useState(false);
  const [workspace, setWorkspace] = useState<WorkspaceView | null>(null);
  const [workspaceInput, setWorkspaceInput] = useState("");
  const [workspacePresets, setWorkspacePresets] = useState<WorkspacePreset[]>([]);
  const [showAllSessions, setShowAllSessions] = useState(false);
  const [sessions, setSessions] = useState<SessionSummary[]>([]);
  const [currentSession, setCurrentSession] = useState("");
  const [sessionDetail, setSessionDetail] = useState<SessionDetail | null>(null);
  const [sessionLoading, setSessionLoading] = useState(false);
  const [appAgent, setAppAgent] = useState<AgentView | null>(null);
  const [degradedSections, setDegradedSections] = useState<Array<DegradedSection | string>>([]);
  const [runtimeConfig, setRuntimeConfig] = useState<RuntimeConfigPayload>({});
  const [selectedProfile, setSelectedProfile] = useState("");
  const [health, setHealth] = useState<HealthPayload>({});
  const [taskPanel, setTaskPanel] = useState<TaskPanelPayload | null>(null);
  const [skillInventory, setSkillInventory] = useState<SkillInventoryPayload | null>(null);
  const [knowledgePanel, setKnowledgePanel] = useState<KnowledgePanelPayload | null>(null);
  const [preview, setPreview] = useState<FilePreviewPayload | null>(null);
  const [drawer, setDrawer] = useState<DrawerKind | null>(null);
  const [sidebarOpen, setSidebarOpen] = useState(false);
  const [sessionQuery, setSessionQuery] = useState("");
  const [chatInput, setChatInput] = useState("");
  const [sending, setSending] = useState(false);
  const [optimisticMessage, setOptimisticMessage] = useState<ChatMessage | null>(null);
  const [sendFailure, setSendFailure] = useState<SendFailure | null>(null);
  const [loading, setLoading] = useState(true);
  const [globalError, setGlobalError] = useState("");
  const textareaRef = useRef<HTMLTextAreaElement>(null);
  const activeProjectRef = useRef(activeProject);
  const workspaceRef = useRef<WorkspaceView | null>(null);
  const projectRequestVersion = useRef(0);
  const currentSessionRef = useRef("");
  const sessionRequestVersion = useRef(0);
  const pollInFlight = useRef(false);
  const requests = useRef(new ScopeRequests());
  const streamReady = useRef(false);
  const sendingRef = useRef(sending);
  sendingRef.current = sending;
  async function request<T = unknown>(path: string, options: RequestInit = {}): Promise<T> {
    const token = requests.current.capture();
    const result = await api<T>(path, { ...options, signal: token.signal });
    if (!requests.current.current(token)) throw new DOMException("scope changed", "AbortError");
    return result;
  }
  function sessionPath(path: string, id = currentSessionRef.current) {
    const target = sessionDetail?.session_id === id ? sessionDetail : sessions.find(item => item.session_id === id);
    const scope = { project_id: target?.project_id ?? workspaceRef.current?.project_id ?? "", workspace_cwd: target?.workspace_cwd || workspaceRef.current?.workspace_cwd || "" };
    return withScope(path, scope);
  }
  const supportingRequestVersion = useRef(0);

  const config = runtimeConfig.config ?? {};
  const runtimeChoices = runtimeConfig.profiles ?? [];
  const projectOverlay = workspace?.overlay === "project" && Boolean(workspace.project_id);
  const selectedProfileReady = runtimeChoices.some(
    (choice) => choice.id === selectedProfile && runtimeChoiceAvailable(choice)
  );
  const submitAvailability = conversationSubmitAvailability(
    runtimeConfig,
    selectedProfileReady
  );
  const historyAvailability = runtimeActionAvailability(runtimeConfig, "history_read");
  const sessionBlock = sessionSubmitBlock(sessionDetail);
  const composerBlocked = loading || sessionLoading || submitAvailability.blocked || !selectedProfile || Boolean(sessionBlock);
  const composerStatusMessage = loading
    ? "正在加载执行器，请稍候…"
    : sessionLoading
      ? "正在加载所选对话，请稍候…"
    : !selectedProfile
      ? "请选择本条消息使用的 Profile。"
      : sessionBlock || submitAvailability.message;
  const stopAvailability = runtimeActionAvailability(runtimeConfig, "task_stop");
  const deleteAvailability = runtimeActionAvailability(runtimeConfig, "session_delete");
  const operator = sessionDetail?.operator;
  const progress = operator?.progress;
  const activeRun = sessionDetail?.active_run ?? null;
  const runState = String(
    activeRun?.state
    || progress?.status
    || sessionDetail?.runtime_status?.state
    || sessionDetail?.latest_run_state
    || sessionDetail?.state
    || ""
  );
  const runtimeActive = isActiveState(runState)
    || Boolean((sessionDetail?.pending_turns ?? []).length)
;
  const activeRunId = activeRuntimeRunId(sessionDetail);
  const fileScope = workspace || { workspace_cwd: "", project_id: "" };
  const currentStopAvailability = taskStopAvailability(
    stopAvailability,
    runtimeActive,
    activeRunId
  );
  const agent = sessionDetail?.agent ?? appAgent ?? buildFallbackAgent(runtimeChoices, config, skillInventory, activeProject);
  const usage = sessionDetail?.usage ?? agent.usage;
  const pendingWorkspaceChange = Boolean(
    currentSession
    && sessionDetail?.workspace_cwd
    && workspace?.workspace_cwd
    && (sessionDetail.workspace_cwd !== workspace.workspace_cwd || sessionDetail.project_id !== workspace.project_id)
  );

  async function refreshState(projectId = activeProject, workspaceCwd = workspaceRef.current?.workspace_cwd || "") {
    const requestVersion = ++projectRequestVersion.current;
    const statePath = workspaceCwd
      ? withProject(`/api/state?workspace_cwd=${encodeURIComponent(workspaceCwd)}`,projectId)
      : withProject("/api/state", projectId);
    const data = await request<AppStatePayload>(statePath);
    if (requestVersion !== projectRequestVersion.current) return null;
    const resolvedWorkspace = data.workspace ?? workspaceRef.current;
    const resolvedProject = String(resolvedWorkspace?.project_id || data.active_project?.id || "");
    activeProjectRef.current = resolvedProject;
    setActiveProject(resolvedProject);
    if (resolvedWorkspace) {
      workspaceRef.current = resolvedWorkspace;
      onScope(resolvedWorkspace);
      setWorkspace(resolvedWorkspace);
      setWorkspaceInput(resolvedWorkspace.workspace_cwd);
      if (!project && resolvedWorkspace.overlay === "none") window.localStorage.setItem(DIRECTORY_STORAGE_KEY, resolvedWorkspace.workspace_cwd);
    }
    const presets = data.workspace_presets ?? resolvedWorkspace?.presets ?? [];
    if (presets.length) setWorkspacePresets(presets);
    if (showAllSessions) {
      const all = await request<{ sessions?: SessionSummary[] }>("/api/chat/sessions?scope=all");
      if (requestVersion !== projectRequestVersion.current) return null;
      setSessions(all.sessions ?? []);
    } else {
      setSessions(data.sessions ?? []);
    }
    setRuntimeConfig(data.runtime_config ?? {});
    const choices = data.runtime_config?.profiles ?? [];
    const configured = data.runtime_config?.config?.chat_profile || "";
    setSelectedProfile((current) => (
      choices.some((choice) => choice.id === current && runtimeChoiceAvailable(choice))
        ? current
        : (
          choices.some((choice) => choice.id === configured && runtimeChoiceAvailable(choice))
            ? configured
            : choices.find(runtimeChoiceAvailable)?.id || ""
        )
    ));
    setAppAgent(data.agent ?? null);
    setDegradedSections(normalizeDegraded(data.degraded_sections));
    return data;
  }

  async function refreshSupportingData(projectId = activeProject) {
    const requestVersion = ++supportingRequestVersion.current;
    setTaskPanel(null);
    setKnowledgePanel(null);
    const overlayEnabled = Boolean(projectId);
    const results = await Promise.allSettled([
      request<HealthPayload>("/api/health"),
      request<SkillInventoryPayload>(withProject("/api/skills/internal/skills", projectId)),
      overlayEnabled
        ? request<TaskPanelPayload>(withProject("/api/skills/internal/tasks", projectId))
        : Promise.resolve({} as TaskPanelPayload),
      overlayEnabled
        ? request<KnowledgePanelPayload>(withProject("/api/skills/internal/knowledge", projectId))
        : Promise.resolve({} as KnowledgePanelPayload)
    ]);
    if (
      requestVersion !== supportingRequestVersion.current
      || activeProjectRef.current !== projectId
    ) return;
    if (results[0].status === "fulfilled") setHealth(results[0].value);
    if (results[1].status === "fulfilled") setSkillInventory(results[1].value);
    if (results[2].status === "fulfilled") setTaskPanel(results[2].value);
    if (results[3].status === "fulfilled") setKnowledgePanel(results[3].value);
  }

  async function refreshAll(projectId = activeProject, loadFirstSession = false) {
    setLoading(true);
    setGlobalError("");
    try {
      const state = await refreshState(projectId);
      if (!state) return;
      await refreshSupportingData(String(state.workspace?.project_id || state.active_project?.id || ""));
      if (loadFirstSession && state.sessions?.[0]) await loadSession(state.sessions[0].session_id);
    } catch (error) {
      if (isAbort(error)) return;
      setGlobalError(friendlyError(error));
      await refreshSupportingData(projectId);
    } finally {
      setLoading(false);
    }
  }

  async function loadSession(sessionId: string) {
    const requestVersion = ++sessionRequestVersion.current;
    currentSessionRef.current = sessionId;
    setCurrentSession(sessionId);
    setSessionLoading(true);
    setSessionDetail(null);
    setSendFailure(null);
    let data: SessionDetail;
    try {
      data = await request<SessionDetail>(
        sessionPath(`/api/chat/sessions/${encodeURIComponent(sessionId)}`, sessionId)
      );
    } catch (error) {
      try {
        await refreshState(activeProjectRef.current);
      } catch {
        // Preserve the original history error; capability refresh is best effort.
      }
      throw error;
    } finally {
      if (
        currentSessionRef.current === sessionId
        && sessionRequestVersion.current === requestVersion
      ) setSessionLoading(false);
    }
    if (
      currentSessionRef.current !== sessionId
      || sessionRequestVersion.current !== requestVersion
    ) return;
    setSessionDetail(data);
    setSidebarOpen(false);
    setSendFailure(null);
  }

  async function refreshCurrentSession() {
    const sessionId = currentSessionRef.current;
    if (!sessionId) return;
    const requestVersion = ++sessionRequestVersion.current;
    let data: SessionDetail;
    try {
      data = await request<SessionDetail>(sessionPath(`/api/chat/sessions/${encodeURIComponent(sessionId)}`, sessionId));
    } catch (error) {
      try {
        await refreshState(activeProjectRef.current);
      } catch {
        // Preserve the original session error; capability refresh is best effort.
      }
      throw error;
    }
    if (
      currentSessionRef.current === sessionId
      && sessionRequestVersion.current === requestVersion
    ) setSessionDetail(data);
  }

  function beginNewSession() {
    sessionRequestVersion.current += 1;
    currentSessionRef.current = "";
    setCurrentSession("");
    setSessionDetail(null);
    setSessionLoading(false);
    setChatInput("");
    setOptimisticMessage(null);
    setSendFailure(null);
    setSidebarOpen(false);
    window.setTimeout(() => textareaRef.current?.focus(), 0);
  }

  async function deleteSession(sessionId: string) {
    if (deleteAvailability.blocked) {
      setGlobalError(deleteAvailability.message);
      return;
    }
    if (!window.confirm("确定移除这个对话？如果任务仍在执行，Workbench 会先停止它。")) return;
    try {
      await request(
        sessionPath(`/api/chat/sessions/${encodeURIComponent(sessionId)}`, sessionId),
        { method: "DELETE" }
      );
      if (currentSession === sessionId) beginNewSession();
      await refreshState(activeProject);
    } catch (error) {
      if (isAbort(error)) return;
      setGlobalError(friendlyError(error));
      try {
        await refreshState(activeProject);
      } catch {
        // Keep the original delete error; capability refresh is best effort.
      }
    }
  }

  async function sendMessage(contentOverride?: string) {
    const content = (contentOverride ?? chatInput).trim();
    if (!content || sending || projectSwitching || loading || sessionLoading) return;
    if (submitAvailability.blocked || sessionBlock) {
      setGlobalError(sessionBlock || submitAvailability.message);
      return;
    }
    const requestProject = activeProjectRef.current;
    const requestWorkspace = workspaceRef.current;
    if (!requestWorkspace?.workspace_cwd) {
      setGlobalError("请先选择有效工作区。");
      return;
    }
    const requestProjectVersion = projectRequestVersion.current;
    const existingSessionId = currentSessionRef.current || currentSession;
    const creating = !existingSessionId;
    const requestId = createRequestId();
    const targetSessionId = existingSessionId || createSessionId();
    sessionRequestVersion.current += 1;

    const pending: ChatMessage = {
      id: `pending-${Date.now()}`,
      role: "user",
      content,
      ts: new Date().toISOString(),
      profile_id: selectedProfile,
      pending: true
    };
    setSending(true);
    setGlobalError("");
    setSendFailure(null);
    setOptimisticMessage(pending);
    setChatInput("");

    let accepted = false;
    let superseded = false;
    const projectIsCurrent = () => (
      activeProjectRef.current === requestProject
      && projectRequestVersion.current === requestProjectVersion
    );
    try {
      if (creating) {
        const created = await request<SessionDetail>(
          "/api/chat/sessions",
          {
            method: "POST",
            body: JSON.stringify({
              session_id: targetSessionId,
              client_request_id: requestId,
              title: titleFromMessage(content),
              first_message: content,
              profile: selectedProfile || config.chat_profile || undefined,
              project: requestWorkspace.project_id || "sinan",
              workspace_cwd: requestWorkspace.workspace_cwd,
              wait_seconds: 0
            })
          }
        );
        if (!projectIsCurrent()) {
          superseded = true;
        } else {
          sessionRequestVersion.current += 1;
          currentSessionRef.current = created.session_id;
          setCurrentSession(created.session_id);
          setSessionDetail(created.messages?.length
            ? created
            : { ...created, messages: [{ ...pending, pending: false }] });
        }
      } else {
        const data = await request<SessionDetail & {
          session?: SessionSummary;
          operator?: SessionDetail["operator"];
          latest_context?: SessionDetail["latest_context"];
        }>(sessionPath(`/api/chat/sessions/${encodeURIComponent(existingSessionId)}/messages`, existingSessionId), {
          method: "POST",
          body: JSON.stringify({
            content,
            client_request_id: requestId,
            profile: selectedProfile || sessionDetail?.profile_id || config.chat_profile || undefined,
            project: requestWorkspace.project_id || "sinan",
            workspace_cwd: requestWorkspace.workspace_cwd,
            wait_seconds: 0
          })
        });
        if (!projectIsCurrent()) {
          superseded = true;
        } else if (data.session_id) {
          setSessionDetail(data);
        } else {
          setSessionDetail((previous) => ({
            ...(previous ?? { session_id: existingSessionId }),
            ...(data.session ?? {}),
            session_id: existingSessionId,
            messages: data.messages ?? [
              ...(previous?.messages ?? []),
              { ...pending, pending: false }
            ],
            events: data.events ?? previous?.events,
            operator: data.operator ?? previous?.operator,
            latest_context: data.latest_context ?? previous?.latest_context,
            pending_turns: data.pending_turns ?? previous?.pending_turns,
            agent: data.agent ?? previous?.agent,
            usage: data.usage ?? previous?.usage,
            active_run: data.active_run ?? previous?.active_run
          }));
        }
      }
      accepted = true;
    } catch (error) {
      if (!projectIsCurrent()) {
        accepted = true;
        superseded = true;
      } else {
        try {
          const recovered = await request<SessionDetail>(
            withScope(`/api/chat/sessions/${encodeURIComponent(targetSessionId)}`, requestWorkspace)
          );
          const matched = (recovered.messages ?? []).some(
            (message) => message.routing?.client_request_id === requestId
          );
          if (matched && projectIsCurrent()) {
            sessionRequestVersion.current += 1;
            currentSessionRef.current = targetSessionId;
            setCurrentSession(targetSessionId);
            setSessionDetail(recovered);
            accepted = true;
          }
        } catch {
          // The original error remains the actionable message.
        }
        if (!accepted) {
          setSendFailure({
            content,
            message: friendlyError(error),
            requestId,
            sessionId: targetSessionId
          });
          try {
            await refreshState(requestProject);
          } catch {
            // Keep the original send error; capability refresh is best effort.
          }
        }
      }
    } finally {
      setOptimisticMessage(null);
      setSending(false);
    }
    if (accepted && !superseded) {
      setSendFailure(null);
      try {
        await refreshState(requestProject);
      } catch (error) {
        setGlobalError(`消息已发送，但对话列表刷新失败：${friendlyError(error)}`);
      }
    }
  }

  async function recoverRequest() {
    if (!sendFailure || !workspaceRef.current) return;
    try {
      await request(withScope(`/api/chat/sessions/${encodeURIComponent(sendFailure.sessionId)}/requests/${encodeURIComponent(sendFailure.requestId)}`, workspaceRef.current));
      await loadSession(sendFailure.sessionId);
      await refreshState();
      setSendFailure(null);
    } catch (error) {
      if (!isAbort(error)) setGlobalError("尚未确认已有任务；未重新提交。请稍后刷新。");
    }
  }

  async function stopCurrentTask() {
    if (!currentSession) return;
    if (currentStopAvailability.blocked) {
      setGlobalError(currentStopAvailability.message);
      return;
    }
    if (!window.confirm("确定停止当前任务？")) return;
    if (!activeRunId) {
      setGlobalError("当前任务缺少 Run ID，无法安全定位并停止。请刷新对话后重试。");
      return;
    }
    try {
      await request(
        sessionPath(`/api/chat/sessions/${encodeURIComponent(currentSession)}/runtime/stop`), {
        method: "POST",
        body: "{}"
      });
      await refreshCurrentSession();
    } catch (error) {
      if (isAbort(error)) return;
      setGlobalError(friendlyError(error));
      try {
        await refreshState(activeProject);
      } catch {
        // Keep the original stop error; capability refresh is best effort.
      }
    }
  }

  async function previewFile(path: string) {
    try {
      setPreview(await request<FilePreviewPayload>(
        withScope(`/api/files?path=${encodeURIComponent(path)}`, fileScope)
      ));
    } catch (error) {
      if (isAbort(error)) return;
      setGlobalError(friendlyError(error));
    }
  }

  async function copyFile(path: string) {
    try {
      const data = await request<FilePreviewPayload>(
        withScope(`/api/files?path=${encodeURIComponent(path)}`, fileScope)
      );
      await navigator.clipboard.writeText(data.text ?? path);
    } catch (error) {
      if (isAbort(error)) return;
      setGlobalError(friendlyError(error));
    }
  }

  async function openFile(path: string) {
    try {
      await request(withScope("/api/files/open", fileScope), {
        method: "POST",
        body: JSON.stringify({ path })
      });
    } catch (error) {
      if (isAbort(error)) return;
      setGlobalError(friendlyError(error));
    }
  }

  async function switchWorkspace(path: string, presetId?: string) {
    const requestedPath = path.trim();
    if (!requestedPath || projectSwitching || (requestedPath === workspaceRef.current?.workspace_cwd && (presetId || "") === (workspaceRef.current?.project_id || ""))) return;
    requests.current.reset();
    sessionRequestVersion.current += 1;
    setPreview(null);
    setSendFailure(null);
    const previousWorkspace = workspaceRef.current;
    const previousProject = activeProjectRef.current;
    projectRequestVersion.current += 1;
    supportingRequestVersion.current += 1;
    setProjectSwitching(true);
    try {
      const switched = await request<WorkspaceView>("/api/workspace/resolve", {
        method: "POST",
        body: JSON.stringify({ path: requestedPath, project_id: presetId })
      });
      workspaceRef.current = switched;
      onScope(switched);
      setWorkspace(switched);
      setWorkspaceInput(switched.workspace_cwd);
      const nextProject = String(switched.project_id || "");
      activeProjectRef.current = nextProject;
      setActiveProject(nextProject);
      await refreshAll(nextProject, false);
    } catch (error) {
      workspaceRef.current = previousWorkspace;
      onScope(previousWorkspace);
      setWorkspace(previousWorkspace);
      activeProjectRef.current = previousProject;
      setActiveProject(previousProject);
      setGlobalError(friendlyError(error));
    } finally {
      setProjectSwitching(false);
    }
  }

  async function saveSettings(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const payload: RuntimeConfig = {
      chat_profile: String(form.get("chat_profile") || "")
    };
    try {
      const saved = await request<RuntimeConfigPayload>("/api/config/runtime", {
        method: "POST",
        body: JSON.stringify(payload)
      });
      const refreshed = await refreshState(activeProject);
      setRuntimeConfig({
        ...(refreshed?.runtime_config ?? saved),
        validation: saved.validation
      });
    } catch (error) {
      if (isAbort(error)) return;
      setGlobalError(friendlyError(error));
    }
  }

  async function validateSettings() {
    try {
      setRuntimeConfig(await request<RuntimeConfigPayload>("/api/config/runtime/validate", {
        method: "POST",
        body: "{}"
      }));
    } catch (error) {
      if (isAbort(error)) return;
      setGlobalError(friendlyError(error));
    }
  }

  useEffect(() => {
    const saved = project ? null : window.localStorage.getItem(DIRECTORY_STORAGE_KEY);
    if (saved) workspaceRef.current = { workspace_cwd: saved, workspace_name: "", overlay: "none" };
    void refreshAll(activeProject, true);
    return () => requests.current.reset();
  }, []);

  useEffect(() => {
    if (loading || !workspaceRef.current) return;
    void refreshState(activeProjectRef.current, workspaceRef.current.workspace_cwd).catch((error) => {
      setGlobalError(friendlyError(error));
    });
  }, [showAllSessions]);

  useEffect(() => {
    if (!currentSession || !active || projectSwitching) return;
    streamReady.current = false;
    let refreshTimer = 0, disposed = false;
    const flush = () => {
      if (disposed) return;
      if (sendingRef.current) { refreshTimer = window.setTimeout(flush, 150); return; }
      void refreshCurrentSession().catch(error => { if (!disposed && !isAbort(error)) setGlobalError(friendlyError(error)); });
    };
    const close = subscribeRuntime(apiUrl(sessionPath(`/api/chat/sessions/${encodeURIComponent(currentSession)}/watch`)), {
      connection: ready => { streamReady.current = ready; },
      event: () => {
        window.clearTimeout(refreshTimer);
        refreshTimer = window.setTimeout(flush, 120);
      }
    });
    return () => { disposed = true; window.clearTimeout(refreshTimer); streamReady.current = false; close(); };
  }, [currentSession, active, workspace?.workspace_cwd, workspace?.project_id, sessionDetail?.project_id, projectSwitching]);

  useEffect(() => {
    if (!currentSession || !active || projectSwitching) return;
    const pollMs = runtimeActive ? 10000 : 30000;
    let cancelled = false;
    let timer = 0;
    const poll = async () => {
      if (cancelled) return;
      if (!streamReady.current && document.visibilityState === "visible" && !sending && !pollInFlight.current) {
        pollInFlight.current = true;
        try {
          await refreshCurrentSession();
        } catch (error) {
          if (!cancelled) setGlobalError(friendlyError(error));
        } finally {
          pollInFlight.current = false;
        }
      }
      if (!cancelled) timer = window.setTimeout(poll, pollMs);
    };
    timer = window.setTimeout(poll, pollMs);
    return () => {
      cancelled = true;
      window.clearTimeout(timer);
    };
  }, [currentSession, runtimeActive, sending, active, projectSwitching]);

  const visibleSessions = useMemo(() => {
    const query = sessionQuery.trim().toLocaleLowerCase();
    if (!query) return sessions;
    return sessions.filter((session) => (session.title || "").toLocaleLowerCase().includes(query));
  }, [sessions, sessionQuery]);

  const messages = useMemo(() => {
    const items = [...(sessionDetail?.messages ?? [])];
    if (optimisticMessage) items.push(optimisticMessage);
    return items;
  }, [sessionDetail?.messages, optimisticMessage]);

  const availableSkills = useMemo(
    () => projectOverlay ? filterSkills(skillInventory?.skills ?? [], activeProject) : [],
    [skillInventory?.skills, activeProject, projectOverlay]
  );

  const suggestions = useMemo(() => {
    const prompts = availableSkills
      .map((skill) => skill.default_prompt)
      .filter((prompt): prompt is string => Boolean(prompt))
      .slice(0, 4);
    return prompts.length >= 3 ? prompts : DEFAULT_SUGGESTIONS;
  }, [availableSkills]);

  const currentFiles = useMemo(() => {
    const candidates: OutputRef[] = [
      ...(operator?.outputs ?? []),
      ...(sessionDetail?.linked_outputs ?? []),
      ...messages.flatMap((message) => message.artifacts ?? [])
    ].map(normalizeOutput);
    const seen = new Set<string>();
    return candidates.filter((file) => {
      if (!file.path || seen.has(file.path)) return false;
      seen.add(file.path);
      return true;
    });
  }, [operator?.outputs, sessionDetail?.linked_outputs, messages]);

  const degradedLabels = degradedSections.map(degradedLabel).filter(Boolean);

  return (
    <main className="workbench-app">
      {sidebarOpen && <button className="scrim sidebar-scrim" aria-label="关闭会话栏" onClick={() => setSidebarOpen(false)} />}

      <aside className={`conversation-sidebar ${sidebarOpen ? "open" : ""}`}>
        <div className="product-brand">
          <div className="brand-mark"><Sparkles size={19} /></div>
          <div>
            <strong>司南 Workbench</strong>
            <span>你的智能工作助手</span>
          </div>
          <button className="icon-button mobile-only" aria-label="关闭会话栏" onClick={() => setSidebarOpen(false)}>
            <X size={18} />
          </button>
        </div>

        {project ? <p className="workspace-field">当前项目 · {workspace?.project_title || project}</p>
          : <WorkspaceSelector workspace={workspace} presets={workspacePresets} busy={projectSwitching} onSwitch={switchWorkspace} />}

        <button className="new-conversation-button" onClick={beginNewSession}>
          <Plus size={17} /> 新对话
        </button>

        <label className="session-search">
          <Search size={15} />
          <input value={sessionQuery} onChange={(event) => setSessionQuery(event.target.value)} placeholder="搜索对话" />
        </label>

        {!project && <button
          className={`session-scope-toggle ${showAllSessions ? "active" : ""}`}
          onClick={() => setShowAllSessions((value) => !value)}
        >
          {showAllSessions ? "只看当前工作区" : "查看全部对话"}
        </button>}

        <div className="session-list" aria-label="对话列表">
          {visibleSessions.map((session) => {
            const sessionActive = requiresStopBeforeDelete(
              session.active_run?.state || session.latest_run_state || session.state
            );
            const rowDeleteAvailability = sessionDeleteAvailability(
              deleteAvailability,
              stopAvailability,
              sessionActive
            );
            return (
              <article
                className={`session-row ${session.session_id === currentSession ? "active" : ""}`}
                key={session.session_id}
              >
                <button className="session-main" onClick={() => void loadSession(session.session_id).catch((error) => setGlobalError(friendlyError(error)))}>
                  <span className={`session-dot ${statusClass(session.active_run?.state || session.latest_run_state || session.state)}`} />
                  <span className="session-copy">
                    <strong>{session.title || "未命名对话"}</strong>
                    <span>
                      {sessionStatusLabel(session)} · {relativeTime(session.updated_at)}
                      {showAllSessions && session.workspace_name ? ` · ${session.workspace_name}` : ""}
                    </span>
                  </span>
                </button>
                <button
                  className="session-delete"
                  aria-label={rowDeleteAvailability.blocked ? `无法删除对话：${rowDeleteAvailability.message}` : "删除对话"}
                  title={
                    rowDeleteAvailability.blocked || rowDeleteAvailability.warning
                      ? rowDeleteAvailability.message
                      : "删除对话"
                  }
                  disabled={rowDeleteAvailability.blocked}
                  onClick={() => void deleteSession(session.session_id)}
                >
                  <Trash2 size={14} />
                </button>
              </article>
            );
          })}
          {!visibleSessions.length && (
            <div className="sidebar-empty">{sessionQuery ? "没有匹配的对话" : "还没有对话，从一个任务开始吧。"}</div>
          )}
        </div>

        <button
          className="sidebar-settings"
          onClick={() => {
            setSidebarOpen(false);
            setDrawer("settings");
          }}
        >
          <Settings size={17} />
          <span>设置与能力</span>
          <ChevronRight size={15} />
        </button>
      </aside>

      <section className="conversation-main">
        <header className="conversation-header">
          <button className="icon-button mobile-menu" aria-label="打开会话栏" onClick={() => setSidebarOpen(true)}>
            <Menu size={19} />
          </button>
          <div className="conversation-title">
            <h1>{sessionLoading ? "正在加载对话…" : sessionDetail?.title || "新对话"}</h1>
            <span className="workspace-summary">
              {workspace?.workspace_name || "工作区未选择"} · {projectOverlay ? workspace?.project_title : "纯 Runtime"}
            </span>
            <button className="agent-chip" onClick={() => setDrawer("agent")}>
              <span className={`agent-presence ${runtimeActive ? "working" : ""}`} />
              {activeOwnerLabel(agent.active_owner)}
              <ChevronRight size={13} />
            </button>
          </div>
          <div className="header-actions">
            <button className="header-action" disabled={!projectOverlay} onClick={() => setDrawer("task")}>
              <Clock3 size={17} /><span>任务</span>
              {runtimeActive && <i className="notification-dot" />}
            </button>
            <button className="header-action" disabled={!projectOverlay} onClick={() => setDrawer("files")}>
              <FileText size={17} /><span>文件</span>
              {currentFiles.length > 0 && <b>{currentFiles.length}</b>}
            </button>
            <button className="icon-button" aria-label="打开助手信息" onClick={() => setDrawer("agent")}>
              <PanelRight size={18} />
            </button>
          </div>
        </header>

        {degradedLabels.length > 0 && (
          <div className="degraded-banner">
            <span>部分信息暂不可用：{degradedLabels.join("、")}。对话区仍可继续使用。</span>
            <button onClick={() => void refreshAll(activeProject)}>重试</button>
          </div>
        )}
        {(historyAvailability.blocked || historyAvailability.warning) && (
          <div className="degraded-banner" role="status">
            <span>{historyAvailability.message}</span>
          </div>
        )}
        {pendingWorkspaceChange && (
          <div className="workspace-change-banner" role="status">
            <span>工作区已切换为 {workspace?.workspace_name}，将在下一条消息生效；当前对话历史不会清空。</span>
            <button onClick={beginNewSession}>在此工作区新开对话</button>
          </div>
        )}
        {globalError && (
          <div className="global-error" role="alert">
            <span>{globalError}</span>
            <button aria-label="关闭错误" onClick={() => setGlobalError("")}><X size={15} /></button>
          </div>
        )}

        <div className={`conversation-scroll ${messages.length ? "" : "empty-state-scroll"}`}>
          {sessionLoading && (
            <section className="welcome-state" aria-busy="true">
              <span className="task-spinner" />
              <h2>正在加载对话…</h2>
              <p>历史消息加载完成前暂不发送，避免写入错误会话。</p>
            </section>
          )}
          {!sessionLoading && !messages.length && !sendFailure && (
            <section className="welcome-state">
              <div className="welcome-icon"><Bot size={28} /></div>
              <h2>今天想完成什么？</h2>
              <p>直接描述目标，Workbench 会自动选择合适的 Agent 和能力来处理。</p>
              <div className="suggestion-grid">
                {suggestions.map((suggestion, index) => (
                  <button
                    key={`${suggestion}-${index}`}
                    onClick={() => {
                      setChatInput(suggestion);
                      window.setTimeout(() => textareaRef.current?.focus(), 0);
                    }}
                  >
                    <Sparkles size={16} />
                    <span>{cleanSuggestion(suggestion)}</span>
                    <ChevronRight size={15} />
                  </button>
                ))}
              </div>
            </section>
          )}

          {(messages.length > 0 || runtimeActive || Boolean(progress?.friendly_error) || Boolean(sendFailure)) && (
            <div className="message-thread">
              {messages.map((message, index) => (
                <MessageBubble
                  key={message.id || message.sequence || `${message.role}-${index}`}
                  message={message}
                  progressActivity={progress?.activity}
                  onPreview={previewFile}
                />
              ))}
              {runtimeActive && (
                <button className="inline-task-card" onClick={() => setDrawer("task")}>
                  <span className="task-spinner" />
                  <span>
                    <strong>{progress?.current_step || "正在处理"}</strong>
                    <small>{progress?.activity || "Workbench 正在完成你的任务…"}</small>
                  </span>
                  <ChevronRight size={16} />
                </button>
              )}
              {!runtimeActive && progress?.friendly_error && (
                <button className="inline-task-card failed" onClick={() => setDrawer("task")}>
                  <span className="task-error-mark">!</span>
                  <span><strong>任务未完成</strong><small>{progress.friendly_error}</small></span>
                  <ChevronRight size={16} />
                </button>
              )}
              {sendFailure && (
                <div className="send-failure" role="alert">
                  <div><strong>提交结果尚未确认</strong><span>{sendFailure.message}</span></div>
                  <button
                    disabled={sending || projectSwitching || composerBlocked}
                    title="仅查询已有事实，不重新发送"
                    onClick={() => void recoverRequest()}
                  >
                    <RefreshCw size={14} /> 刷新并查找
                  </button>
                </div>
              )}
            </div>
          )}
        </div>

        <div className="composer-wrap">
          <form
            className="composer"
            onSubmit={(event) => {
              event.preventDefault();
              void sendMessage();
            }}
          >
            <label className="composer-profile">
              <span>Profile</span>
              <select
                aria-label="本条消息使用的 Profile"
                value={selectedProfile}
                disabled={sending || projectSwitching || loading || sessionLoading}
                onChange={(event) => setSelectedProfile(event.target.value)}
              >
                {!selectedProfile && <option value="" disabled>选择 Profile</option>}
                {runtimeChoices.map((choice) => (
                  <option
                    key={`composer-${choice.id}`}
                    value={choice.id}
                    disabled={!runtimeChoiceAvailable(choice)}
                  >
                    {choiceLabel(choice)}{runtimeChoiceAvailable(choice) ? "" : "（不可用）"}
                  </option>
                ))}
              </select>
            </label>
            <textarea
              ref={textareaRef}
              rows={1}
              value={chatInput}
              disabled={sending || projectSwitching || composerBlocked}
              placeholder={
                loading
                  ? "正在加载执行器…"
                  : sessionLoading
                    ? "正在加载所选对话…"
                  : submitAvailability.blocked
                    ? "请先选择可用执行器…"
                    : "描述你想完成的任务…"
              }
              onChange={(event) => setChatInput(event.target.value)}
              onKeyDown={(event: KeyboardEvent<HTMLTextAreaElement>) => {
                if (event.key === "Enter" && !event.shiftKey && !event.nativeEvent.isComposing) {
                  event.preventDefault();
                  void sendMessage();
                }
              }}
            />
            <button
              className="send-button"
              type="submit"
              disabled={!chatInput.trim() || sending || projectSwitching || composerBlocked}
              aria-label={composerBlocked ? `无法发送：${composerStatusMessage}` : "发送"}
              title={composerBlocked ? composerStatusMessage : "发送"}
            >
              {sending ? <span className="button-spinner" /> : <SendHorizontal size={18} />}
            </button>
          </form>
          {composerBlocked ? (
            <p className="composer-capability blocked" role="status">{composerStatusMessage}</p>
          ) : submitAvailability.warning ? (
            <p className="composer-capability warning" role="status">{submitAvailability.message}</p>
          ) : (
            <p>Workbench 会自动选择合适的 Agent；Enter 发送，Shift + Enter 换行</p>
          )}
        </div>
      </section>

      {drawer && (
        <>
          <button className="scrim drawer-scrim" aria-label="关闭侧栏" onClick={() => setDrawer(null)} />
          <aside className="detail-drawer">
            <header className="drawer-header">
              <div>
                <span>{drawerEyebrow(drawer)}</span>
                <h2>{drawerTitle(drawer)}</h2>
              </div>
              <button className="icon-button" aria-label="关闭侧栏" onClick={() => setDrawer(null)}>
                <X size={18} />
              </button>
            </header>
            <div className="drawer-body">
              {drawer === "agent" && (
                <AgentDrawer
                  agent={agent}
                  usage={usage}
                  skills={availableSkills}
                  runtimeChoices={runtimeChoices}
                  config={config}
                />
              )}
              {drawer === "task" && (
                <TaskPanel
                  session={sessionDetail}
                  active={runtimeActive}
                  stopAvailability={currentStopAvailability}
                  onStop={stopCurrentTask}
                  onFiles={() => setDrawer("files")}
                />
              )}
              {drawer === "files" && (
                <AssetsDrawer workspace={workspace} files={currentFiles} onPreview={previewFile} onCopy={copyFile} onOpen={openFile} />
              )}
              {drawer === "settings" && (
                <SettingsPanel
                  config={config}
                  runtimeChoices={runtimeChoices}
                  validation={runtimeConfig.validation}
                  health={health}
                  skills={availableSkills}
                  tasks={taskPanel}
                  knowledge={knowledgePanel}
                  onSave={saveSettings}
                  onValidate={validateSettings}
                />
              )}
            </div>
          </aside>
        </>
      )}

      {preview && (
        <div className="modal-layer">
          <button className="scrim" aria-label="关闭预览" onClick={() => setPreview(null)} />
          <section className="preview-modal">
            <header>
              <div><span>文件预览</span><h2>{displayFileName(preview.path)}</h2></div>
              <button className="icon-button" onClick={() => setPreview(null)}><X size={18} /></button>
            </header>
            <FilePreview preview={preview} />
          </section>
        </div>
      )}

      {loading && (
        <div className="loading-indicator"><span className="button-spinner dark" /> 正在同步</div>
      )}
    </main>
  );
}

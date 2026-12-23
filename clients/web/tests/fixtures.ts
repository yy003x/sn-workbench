import type { Agent, Config, Event, Permission, Session } from "@snw/api-client";

export const SESSION_ID = "ses_TEST";
export const TURN_ID = "trn_1";

/** 依次编号的事件工厂。 */
export function eventFactory(sessionId = SESSION_ID) {
  let seq = 0;
  const ev = (type: string, data: unknown, turnId: string | null = TURN_ID): Event => ({
    seq: ++seq,
    session_id: sessionId,
    turn_id: turnId,
    type,
    data,
    created_at: "2026-12-23T08:00:00.000Z",
  });
  const update = (data: Record<string, unknown>, turnId: string | null = TURN_ID) => ev("agent.update", data, turnId);
  const chunk = (sessionUpdate: string, text: string) => update({ sessionUpdate, content: { type: "text", text } });
  return { ev, update, chunk };
}

export function permission(overrides: Partial<Permission> = {}): Permission {
  return {
    id: "prm_1",
    session_id: SESSION_ID,
    turn_id: TURN_ID,
    tool_call: {
      toolCallId: "edit-in-1",
      title: "Write mock.txt",
      kind: "edit",
      locations: [{ path: "/tmp/ws/mock.txt" }],
      rawInput: { path: "/tmp/ws/mock.txt" },
    },
    options: [
      { optionId: "allow-once", name: "Allow once", kind: "allow_once" },
      { optionId: "allow-always", name: "Always allow", kind: "allow_always" },
      { optionId: "reject-once", name: "Reject", kind: "reject_once" },
      { optionId: "reject-always", name: "Always reject", kind: "reject_always" },
    ],
    status: "pending",
    decision_option_id: null,
    decided_by: null,
    created_at: "2026-12-23T08:00:00.000Z",
    expires_at: "2026-12-23T08:10:00.000Z",
    decided_at: null,
    ...overrides,
  };
}

export function session(overrides: Partial<Session> = {}): Session {
  return {
    id: SESSION_ID,
    agent: "mock",
    workspace: "/tmp/ws/demo",
    mode: "ask",
    model: null,
    effort: null,
    title: "演示会话",
    status: "ready",
    acp_session_id: "acp-1",
    last_error: null,
    created_at: "2026-12-23T08:00:00.000Z",
    updated_at: "2026-12-23T08:00:00.000Z",
    closed_at: null,
    turn_count: 1,
    pending_permissions: 0,
    ...overrides,
  };
}

const capabilities = {
  load_session: true,
  resume_session: false,
  list_sessions: true,
  close_session: true,
  prompt: { image: false, audio: false, embedded_context: true },
};

export const mockAgent: Agent = {
  id: "mock",
  name: "Mock Agent",
  available: true,
  unavailable_reason: null,
  install_hint: "make setup && make build-agents",
  modes: ["read-only", "workspace-write", "ask", "full-access"],
  isolation: "full",
  sandboxed_exec: false,
  capabilities,
  config_options: [
    {
      id: "model",
      name: "Model",
      category: "model",
      type: "select",
      current_value: "mock-small",
      options: [
        { value: "mock-small", name: "Mock Small", description: "fast" },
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
    { id: "default", name: "Default" },
    { id: "plan", name: "Plan" },
  ],
  probed_at: "2026-12-23T07:59:00.000Z",
  probe_error: null,
};

export const pyAgent: Agent = {
  id: "pyexample",
  name: "Python Example",
  available: true,
  unavailable_reason: null,
  install_hint: "make setup",
  modes: ["read-only", "workspace-write", "ask"],
  isolation: "partial",
  sandboxed_exec: false,
  capabilities,
  config_options: [],
  native_modes: [],
  probed_at: "2026-12-23T07:59:00.000Z",
  probe_error: null,
};

export const claudeAgent: Agent = {
  id: "claude",
  name: "Claude Code",
  available: false,
  unavailable_reason: "找不到命令 claude-agent-acp",
  install_hint: "make setup",
  modes: ["read-only"],
  isolation: "partial",
  sandboxed_exec: false,
  capabilities: null,
  config_options: [],
  native_modes: [],
  probed_at: null,
  probe_error: null,
};

/** 只开放了 full-access、而服务配置没有允许完全访问的执行器（服务层返回的 modes 为空）。 */
export const piAgent: Agent = {
  id: "pi",
  name: "Pi",
  available: true,
  unavailable_reason: null,
  install_hint: "make setup",
  modes: [],
  isolation: "partial",
  sandboxed_exec: false,
  capabilities,
  config_options: [],
  native_modes: [],
  probed_at: "2026-12-23T07:59:00.000Z",
  probe_error: null,
};

export const config: Config = {
  agent_env: { allow: ["PATH", "HOME"] },
  agents_file: "",
  config_file: "/tmp/snw/config.yaml",
  data_dir: "/tmp/snw/data",
  limits: {
    approval_timeout: "10m",
    idle_timeout: "15m",
    max_live_sessions: 8,
    max_queued_turns: 4,
    max_running_turns: 4,
    max_wait: "30m",
    prompt_max_bytes: 262144,
    request_max_bytes: 1048576,
  },
  listen: { tcp: "127.0.0.1:8790", unix: "/tmp/snw/data/workbench.sock" },
  policy: { allow_fetch: false, allow_full_access: true },
  root_dir: "/repo",
  workspace_roots: ["/tmp/ws"],
};

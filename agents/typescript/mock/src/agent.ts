/**
 * snw-mock-agent：测试用的 ACP agent，不调用模型，按指令选择的场景输出（见 scenarios.ts）。
 *
 * 环境变量：
 *   SNW_MOCK_STATE_DIR    状态目录，默认 `<系统临时目录>/snw-mock-agent`（结构见 state.ts）
 *   SNW_MOCK_NO_LOAD=1    不声明也不处理 session/load
 *   SNW_MOCK_NO_RESUME=1  不声明也不处理 session/resume
 */
import { randomUUID } from "node:crypto";
import { tmpdir } from "node:os";
import path from "node:path";
import { acp, promptText, sendUpdate, type StreamTap } from "@snw/agent-kit";
import {
  applyConfig,
  checkMode,
  configOptions,
  defaultConfig,
  DEFAULT_MODE,
  modeState,
} from "./options.js";
import { runScenario, Turn, type ActiveSession, type ParsedPrompt } from "./scenarios.js";
import { CallRecorder, StateStore, type SessionState } from "./state.js";

export const AGENT_NAME = "snw-mock-agent";
export const AGENT_VERSION = "0.1.0";

export interface MockConfig {
  stateDir: string;
  loadSession: boolean;
  resumeSession: boolean;
}

export function configFromEnv(env: NodeJS.ProcessEnv = process.env): MockConfig {
  return {
    stateDir: env.SNW_MOCK_STATE_DIR || path.join(tmpdir(), "snw-mock-agent"),
    loadSession: env.SNW_MOCK_NO_LOAD !== "1",
    resumeSession: env.SNW_MOCK_NO_RESUME !== "1",
  };
}

/** 解析指令：第一行是 `scenario:<名称> [参数…]` 时按它选场景，否则为 echo。 */
export function parsePrompt(text: string): ParsedPrompt {
  const newline = text.indexOf("\n");
  const first = (newline === -1 ? text : text.slice(0, newline)).trim();
  if (!first.startsWith("scenario:")) {
    return { scenario: "echo", args: [], body: text, text };
  }
  const [name = "", ...args] = first.slice("scenario:".length).trim().split(/\s+/);
  return {
    scenario: name || "echo",
    args: args.filter(Boolean),
    body: newline === -1 ? "" : text.slice(newline + 1),
    text,
  };
}

/** 指令第一行写 scenario:<名称> 选择场景，不写时为 echo。 */
export function scenarioOf(prompt: string): string {
  return parsePrompt(prompt).scenario;
}

export interface MockAgent {
  app: acp.AgentApp;
  /** 记录客户端调用（calls.jsonl）的连接旁路，交给 runStdioAgent。 */
  tap: StreamTap;
}

export function createMockAgent(config: MockConfig): MockAgent {
  const store = new StateStore(config.stateDir);
  const recorder = new CallRecorder(store);
  const sessions = new Map<string, ActiveSession>();
  let clientCapabilities: acp.ClientCapabilities | undefined;

  const requireActive = (sessionId: string): ActiveSession => {
    const session = sessions.get(sessionId);
    if (!session) throw acp.RequestError.sessionNotFound(sessionId);
    return session;
  };

  const save = (state: SessionState): void => {
    state.updatedAt = new Date().toISOString();
    store.save(state);
  };

  /** 从状态目录恢复会话（可以是别的进程创建的），cwd 必须和创建时一致。 */
  const restore = (sessionId: string, cwd: string): SessionState => {
    requireAbsolute(cwd);
    const state = store.read(sessionId);
    if (!state) throw acp.RequestError.sessionNotFound(sessionId);
    if (path.resolve(state.cwd) !== path.resolve(cwd)) {
      throw acp.RequestError.invalidParams(
        { sessionId, cwd, expected: state.cwd },
        "cwd does not match the session",
      );
    }
    return state;
  };

  const activate = (state: SessionState): void => {
    sessions.get(state.sessionId)?.running?.abort();
    sessions.set(state.sessionId, { state });
  };

  const setupResponse = (state: SessionState) => ({
    modes: modeState(state.modeId),
    configOptions: configOptions(state.config),
  });

  const app = acp
    .agent({ name: AGENT_NAME })
    .onRequest(acp.methods.agent.initialize, ({ params }) => {
      clientCapabilities = params.clientCapabilities;
      return {
        protocolVersion: acp.PROTOCOL_VERSION,
        agentCapabilities: {
          loadSession: config.loadSession,
          promptCapabilities: { image: false, audio: false, embeddedContext: false },
          mcpCapabilities: { http: false, sse: false },
          sessionCapabilities: { close: {}, ...(config.resumeSession ? { resume: {} } : {}) },
        },
        agentInfo: { name: AGENT_NAME, title: "SNW Mock Agent", version: AGENT_VERSION },
        authMethods: [],
      };
    })
    .onRequest(acp.methods.agent.session.new, ({ params }) => {
      requireAbsolute(params.cwd);
      const now = new Date().toISOString();
      const state: SessionState = {
        sessionId: `mock-${randomUUID()}`,
        cwd: params.cwd,
        modeId: DEFAULT_MODE,
        config: defaultConfig(),
        usedTokens: 0,
        createdAt: now,
        updatedAt: now,
      };
      store.save(state);
      activate(state);
      return { sessionId: state.sessionId, ...setupResponse(state) };
    })
    .onRequest(acp.methods.agent.session.close, ({ params }) => {
      sessions.get(params.sessionId)?.running?.abort();
      sessions.delete(params.sessionId);
      return {};
    })
    .onRequest(acp.methods.agent.session.setMode, ({ params }) => {
      const session = requireActive(params.sessionId);
      checkMode(params.modeId);
      session.state.modeId = params.modeId;
      save(session.state);
      return {};
    })
    .onRequest(acp.methods.agent.session.setConfigOption, ({ params }) => {
      const session = requireActive(params.sessionId);
      session.state.config = applyConfig(session.state.config, params);
      save(session.state);
      return { configOptions: configOptions(session.state.config) };
    })
    .onRequest(acp.methods.agent.session.prompt, async ({ params, client, signal }) => {
      const session = requireActive(params.sessionId);
      if (session.running) {
        throw acp.RequestError.invalidRequest(
          { sessionId: params.sessionId },
          "a prompt turn is already running in this session",
        );
      }
      const controller = new AbortController();
      const onAbort = () => controller.abort();
      signal.addEventListener("abort", onAbort, { once: true });
      session.running = controller;
      try {
        const turn = new Turn(client, session, store, controller.signal, clientCapabilities);
        return await runScenario(turn, parsePrompt(promptText(params.prompt)));
      } finally {
        signal.removeEventListener("abort", onAbort);
        if (session.running === controller) session.running = undefined;
      }
    })
    .onNotification(acp.methods.agent.session.cancel, ({ params }) => {
      sessions.get(params.sessionId)?.running?.abort();
    });

  if (config.loadSession) {
    // 先按顺序回放历史，全部发出后再回复。
    app.onRequest(acp.methods.agent.session.load, async ({ params, client }) => {
      const state = restore(params.sessionId, params.cwd);
      for (const update of store.readHistory(state.sessionId)) {
        await sendUpdate(client, state.sessionId, update);
      }
      activate(state);
      return setupResponse(state);
    });
  }
  if (config.resumeSession) {
    app.onRequest(acp.methods.agent.session.resume, ({ params }) => {
      const state = restore(params.sessionId, params.cwd);
      activate(state);
      return setupResponse(state);
    });
  }

  return { app, tap: { onIncoming: recorder.onIncoming, onOutgoing: recorder.onOutgoing } };
}

function requireAbsolute(cwd: string): void {
  if (!path.isAbsolute(cwd)) {
    throw acp.RequestError.invalidParams({ cwd }, "cwd must be an absolute path");
  }
}

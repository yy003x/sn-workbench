import { acp } from "@snw/agent-kit";

/** 原生模式。模式只记录和回报，不改变任何场景的行为，审批一律由客户端决定。 */
export const MODES: readonly acp.SessionMode[] = [
  { id: "default", name: "Default", description: "Ask before edits and commands" },
  { id: "plan", name: "Plan", description: "Read-only planning" },
  { id: "acceptEdits", name: "Accept edits", description: "Edits are expected to be approved" },
];
export const DEFAULT_MODE = "default";

interface ConfigDefinition {
  id: string;
  name: string;
  category: string;
  defaultValue: string;
  values: readonly { value: string; name: string }[];
}

/** 会话配置项。 */
export const CONFIG: readonly ConfigDefinition[] = [
  {
    id: "model",
    name: "Model",
    category: "model",
    defaultValue: "mock-small",
    values: [
      { value: "mock-small", name: "Mock Small" },
      { value: "mock-large", name: "Mock Large" },
    ],
  },
  {
    id: "thought_level",
    name: "Thought level",
    category: "thought_level",
    defaultValue: "medium",
    values: [
      { value: "low", name: "Low" },
      { value: "medium", name: "Medium" },
      { value: "high", name: "High" },
    ],
  },
];

export type ConfigValues = Record<string, string>;

export function defaultConfig(): ConfigValues {
  return Object.fromEntries(CONFIG.map((option) => [option.id, option.defaultValue]));
}

export function modeState(currentModeId: string): acp.SessionModeState {
  return { currentModeId, availableModes: MODES.map((mode) => ({ ...mode })) };
}

export function configOptions(values: ConfigValues): acp.SessionConfigOption[] {
  return CONFIG.map((option) => ({
    type: "select",
    id: option.id,
    name: option.name,
    category: option.category,
    currentValue: values[option.id] ?? option.defaultValue,
    options: option.values.map((value) => ({ ...value })),
  }));
}

/** 检查模式 id，不支持时抛出 -32602，data 里列出允许的取值。 */
export function checkMode(modeId: string): void {
  if (!MODES.some((mode) => mode.id === modeId)) {
    throw acp.RequestError.invalidParams(
      { modeId, allowed: MODES.map((mode) => mode.id) },
      `unknown mode ${JSON.stringify(modeId)}`,
    );
  }
}

/** 检查配置项和取值，返回新的取值表；不支持时抛出 -32602，data 里列出允许的取值。 */
export function applyConfig(
  values: ConfigValues,
  request: acp.SetSessionConfigOptionRequest,
): ConfigValues {
  const option = CONFIG.find((candidate) => candidate.id === request.configId);
  if (!option) {
    throw acp.RequestError.invalidParams(
      { configId: request.configId, allowed: CONFIG.map((candidate) => candidate.id) },
      `unknown config option ${JSON.stringify(request.configId)}`,
    );
  }
  const allowed = option.values.map((value) => value.value);
  if (typeof request.value !== "string" || !allowed.includes(request.value)) {
    throw acp.RequestError.invalidParams(
      { configId: option.id, value: request.value, allowed },
      `invalid value for ${option.id}`,
    );
  }
  return { ...values, [option.id]: request.value };
}

import { reactive } from "vue";

const variables = {
  baseUrl: "PI_EXPERT_LLM_BASE_URL", apiKey: "PI_EXPERT_LLM_API_KEY",
  protocol: "PI_EXPERT_LLM_PROTOCOL", customEndpoint: "PI_EXPERT_LLM_CUSTOM_ENDPOINT", maxOutputTokens: "PI_EXPERT_LLM_MAX_OUTPUT_TOKENS",
  modelCandidates: "PI_EXPERT_LLM_MODEL_CANDIDATES", model: "PI_EXPERT_LLM_MODEL",
};
type Field = keyof typeof variables;
// 协议取值由中心校验；这里只给出展示名，路径以中心下发的 protocolPaths 为准。
export const protocolLabels: Record<string, string> = {
  "openai-chat": "OpenAI Chat Completions", "openai-responses": "OpenAI Responses", anthropic: "Anthropic Messages",
};
interface Connection {
  baseUrl: string | null; endpoint: string | null; protocol: string; protocolPaths: Record<string, string>;
  customEndpoint: boolean; maxOutputTokens: number | null;
  modelCandidates: string[]; model: string | null;
  envFile: string; keyConfigured: boolean; keyReference: string | null; error: string | null;
  sources: Partial<Record<Field, "env" | "file" | null>>;
}
export type ModelEditor = { kind: "create" } | { kind: "edit"; id: string };
export function useModelSettings(editor: ModelEditor | null) {
  const connection = reactive<Connection>({ baseUrl: null, endpoint: null, protocol: "openai-chat", protocolPaths: {},
    customEndpoint: false, maxOutputTokens: null, modelCandidates: [], model: null,
    envFile: "", keyConfigured: false, keyReference: null, error: null, sources: {} });
  const model = reactive({
    connection,
    editor,
    form: { endpoint: "", apiKey: "", protocol: "openai-chat", maxOutputTokens: "", model: "", modelId: "", activate: false },
    skills: [] as string[], busy: false,
    locked(field: Field) { return model.busy || connection.sources[field] === "env"; },
    reset() {
      // Key 只进不出，切换页面和保存成功后都清空输入。
      Object.assign(model.form, { endpoint: connection.endpoint ?? "", apiKey: "", protocol: connection.protocol,
        maxOutputTokens: connection.maxOutputTokens?.toString() ?? "",
        model: connection.model ?? "", modelId: editor?.kind === "edit" ? editor.id : "", activate: false });
    },
    get requestUrl(): string {
      // 基础地址由环境固定时，协议切换仍须展示部署配置解析出的地址。
      if (!connection.customEndpoint && connection.baseUrl && model.form.endpoint === connection.endpoint)
        return connection.baseUrl.replace(/\/+$/, "") + (connection.protocolPaths[model.form.protocol] ?? "");
      return model.form.endpoint;
    },
    changes() {
      const update: Partial<Record<Field, string>> & { addModel?: string; editModel?: { id: string; newId: string } } = {};
      for (const field of ["protocol", "maxOutputTokens", "model"] as const) {
        if (connection.sources[field] === "env") continue;
        const value = model.form[field].trim();
        if (value !== String(connection[field] ?? "")) update[field] = value;
      }
      if (editor) {
        const id = model.form.modelId.trim();
        if (editor.kind === "create") update.addModel = id;
        else update.editModel = { id: editor.id, newId: id };
        if (model.form.activate) update.model = editor.kind === "create" ? id : editor.id;
      }
      if (model.form.apiKey && connection.sources.apiKey !== "env") update.apiKey = model.form.apiKey.trim();
      const url = model.requestUrl.trim();
      if (connection.sources.baseUrl !== "env" && model.form.endpoint.trim() !== (connection.endpoint ?? "")) {
        if (connection.sources.customEndpoint === "env" && !connection.customEndpoint) {
          const path = connection.protocolPaths[model.form.protocol];
          if (!path || (url && !url.endsWith(path))) throw new Error(`当前部署要求请求 URL 以 ${path} 结尾`);
          update.baseUrl = url.slice(0, -path.length);
        } else {
          update.baseUrl = url;
          if (!connection.customEndpoint) update.customEndpoint = "true";
        }
      }
      return update;
    },
    get fileNote() {
      const fixed = (Object.keys(variables) as Field[]).filter(key => connection.sources[key] === "env").map(key => variables[key]);
      return "保存到 " + (connection.envFile || "中心 env 文件") + "（权限 0600）。" + (fixed.length ? fixed.join("、") + " 由进程环境变量提供，优先于文件。" : "");
    },
  });
  return model;
}
export type ModelSettings = ReturnType<typeof useModelSettings>;

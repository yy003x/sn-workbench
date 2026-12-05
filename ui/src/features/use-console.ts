import { computed, onMounted, onScopeDispose, reactive, ref } from "vue";
import type { CenterHost } from "../host.ts";
import { requestJson } from "../services/center-client.ts";

function object(value: unknown): Record<string, unknown> {
  if (value === null || typeof value !== "object" || Array.isArray(value)) throw new Error("中心响应格式无效");
  return Object.fromEntries(Object.entries(value));
}
function rows(value: unknown) {
  if (!Array.isArray(value)) throw new Error("中心响应缺少列表");
  return value.map(object);
}
function text(value: unknown) {
  if (typeof value !== "string") throw new Error("中心响应缺少文本字段");
  return value;
}
const json = (value: unknown) => JSON.stringify(value, null, 2);
const serviceActions = { status: "健康状态", logs: "日志", start: "启动服务", stop: "停止服务", restart: "重启服务" };

export function useConsole(host: CenterHost) {
  const lifetime = new AbortController();
  onScopeDispose(() => lifetime.abort());
  const busy = ref(false), notice = ref(""), output = ref("");
  const services = ref<{ name: string; status: string }[]>([]);
  const operations = ref<{ name: string; description: string; required: string[]; readOnly: boolean }[]>([]);
  const defaults = new Map<string, unknown>();
  const form = reactive({ workspace: "", page: 1, taskId: "", operation: "list", action: "", parameters: "{}", path: "" });
  const selected = computed(() => operations.value.find(op => op.name === form.operation));
  const actions = ref<string[] | null>(null), help = ref(""), listSummary = ref("");
  const tasks = ref<{ id: string; label: string }[]>([]);
  const links = ref<{ label: string; url: string }[]>([]);

  async function request(path: string, body: unknown = {}) {
    const { response, data } = await requestJson(host, path, body, lifetime.signal);
    output.value = json(data);
    const prefix = "HTTP " + response.status + " · ";
    if (!response.ok) {
      const detail = object(data).error;
      const message = detail && typeof detail === "object" && "message" in detail ? String(detail.message) : response.statusText;
      throw new Error(prefix + message);
    }
    if (path === "/api/publish") notice.value = prefix + "发布副本已生成，请使用返回的阅读/下载地址；文件服务可达性需另行确认";
    else if (/^\/api\/services\/[^/]+\/(start|stop|restart)$/.test(path)) notice.value = prefix + "服务管理操作完成，不表示 Task 已停止或业务完成";
    else if (path.endsWith("/invoke")) notice.value = prefix + "调用回执已返回；后台业务是否完成，以 Workspace 声明的 completion 和结果为准";
    else if ([201, 202].includes(response.status)) notice.value = prefix + "已受理，不表示 Task 完成；请查询任务状态";
    else notice.value = prefix + "请求已完成，请以响应内容为准";
    return object(data);
  }
  async function run(action: () => Promise<unknown>) {
    if (busy.value) return;
    busy.value = true;
    try { await action(); }
    catch (error) { notice.value = (error instanceof Error ? error.message : String(error)) + "；请求不会自动重试。"; }
    finally { busy.value = false; }
  }
  function taskRequest(op: string, body?: unknown) {
    if (!form.workspace) throw new Error("请先选择 Workspace 服务");
    return request("/api/workspaces/" + encodeURIComponent(form.workspace) + "/" + op, body);
  }
  function setParameters() {
    const fields = selected.value?.required ?? [];
    form.parameters = json(Object.fromEntries(fields.map(key => [key,
      ["taskId", "sourceTaskId"].includes(key) ? form.taskId : key === "action" ? form.action : defaults.get(key) ?? ""])));
  }
  function resetWorkspace() {
    tasks.value = []; listSummary.value = ""; actions.value = null; help.value = ""; form.action = ""; form.taskId = ""; setParameters();
  }
  async function refresh() {
    const data = await request("/api/services");
    services.value = rows(data.services).map(s => ({ name: text(s.name), status: String(s.error ?? (s.running ? "运行中（进程）" : "未运行")) }));
    if (form.workspace && !services.value.some(s => s.name === form.workspace)) { form.workspace = ""; resetWorkspace(); }
  }
  async function manage(service: string, op: keyof typeof serviceActions) {
    const writes = op !== "status" && op !== "logs";
    if (writes && !host.confirm(serviceActions[op] + " " + service + "？服务停止/重启不会停止 Task。")) return;
    const data = await request("/api/services/" + encodeURIComponent(service) + "/" + op);
    if (op === "logs") output.value = typeof data.logs === "string" ? data.logs : json(data.logs);
    if (writes) {
      const receipt = notice.value;
      await refresh();
      notice.value = receipt;
    }
  }
  async function loadHelp() {
    const data = await taskRequest("help");
    help.value = json(data);
    actions.value = rows(object(data.expert).actions).map(action => text(action.name));
    form.action = "";
  }
  async function listTasks() {
    const data = await taskRequest("list", { page: Number(form.page), pageSize: 20 });
    listSummary.value = "第 " + data.page + " 页 / 共 " + data.totalPages + " 页，" + data.total + " 个任务";
    tasks.value = rows(data.tasks).map(t => ({ id: text(t.taskId), label: [t.taskId, t.status, t.controlState].join(" · ") }));
  }
  function queryTask(op: "status" | "result", id = form.taskId) {
    form.taskId = id; setParameters();
    return taskRequest(op, { taskId: id });
  }
  async function execute() {
    const op = selected.value;
    if (!op) throw new Error("请选择 API 操作");
    const params = JSON.parse(form.parameters);
    if (!op.readOnly && !host.confirm("向 " + form.workspace + " 提交 " + op.name + "？\n" + op.description + "\n" + JSON.stringify(params) + "\n可能产生外部副作用，受理不等于完成。")) return;
    const result = await taskRequest(op.name, params);
    if (typeof result.taskId === "string") form.taskId = result.taskId;
  }
  async function publish() {
    if (!host.confirm("显式公开此文件及引用附件的稳定副本？\n" + form.path + "\n不会覆盖旧 URL，不会自动删除。")) return;
    const data = await request("/api/publish", { path: form.path });
    links.value = [];
    links.value = [["阅读", data.url], ["下载原文", data.downloadUrl]].map(([name, value]) => {
      const url = new URL(text(value));
      if (!["http:", "https:"].includes(url.protocol)) throw new Error("无效发布 URL");
      return { label: name + "：" + url.href, url: url.href };
    });
  }
  onMounted(() => void run(async () => {
    const catalog = await request("/api/catalog");
    operations.value = rows(catalog.apis).map(op => {
      if (!Array.isArray(op.required)) throw new Error("API 缺少必填字段清单");
      return { name: text(op.name), description: text(op.description), required: op.required.map(text), readOnly: op.readOnly === true };
    });
    for (const [key, field] of Object.entries(object(catalog.fields))) defaults.set(key, object(field).default);
    setParameters();
    await refresh();
  }));
  return { form, operations, selected, setParameters, actions, help, services, serviceActions, tasks, listSummary,
    busy, notice, output, links, run, refresh, manage, resetWorkspace, loadHelp, listTasks, queryTask, execute, publish };
}

<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref, watch } from "vue";
import AppBar from "../components/app-bar.vue";
import PageCrumb from "../components/page-crumb.vue";
import UiButton from "../components/ui-button.vue";
import CenterLink from "../components/center-link.vue";
import { initialProject, projectApi, useCenterHost } from "../host";
import { statusText } from "../features/task-status";
import { AcpConnection } from "../features/acp-connection";

interface Permission { id: string; title: string; options: { optionId: string; name: string }[]; answer?: string | null }
interface Step { stageId: string; stepId: string; runner: string; models: string[]; status: string }
interface Attempt { attemptId: string; stageId: string; stepId: string; runner: string; model?: string; open: boolean; steering: boolean; permissions: Permission[] }
interface Delivery { name: string; url: string; external?: boolean; attemptId: string; stageId: string; stepId: string }
interface Receipt extends Permission { attemptId: string; runId?: string; status: string }
interface State { sessionId: string; runId?: string; cwd: string; goal?: string; status: string; reason?: string; attempts: Attempt[];
  steps: Step[]; decisions: {version: number; text: string}[]; unconfirmedAttempts?: string[]; files: Delivery[]; nextFile?: number | null; resultCount?: number }
interface Options { cwd: string; runners: { id: string; command: string; installed: boolean }[];
  workflows: { id: string; name: string; cwd: string }[] }
const host = useCenterHost(), project = initialProject(host.currentUrl());
const sid = ref(host.currentUrl().searchParams.get("id") || "");
const opts = ref<Options>(), state = ref<State>(), goal = ref(""), extra = ref(""), cwd = ref("");
const workflow = ref(""), runner = ref("codex"), model = ref(""), selected = ref("");
const events = ref<{seq: number; text: string}[]>([]), error = ref(""), connected = ref(false), busy = ref(false), sending = ref(false);
const connecting = ref(false), reconciling = ref(false);
const preview = ref<{file: Delivery; body?: string; error?: string}>();
let previewRequest: AbortController | undefined;
const moreFiles = ref<Delivery[]>([]), nextFile = ref<number | null>(null), loadingFiles = ref(false);
const receipts = ref<Receipt[]>(), before = ref<number | null>(null), loadingReceipts = ref(false);
const receiptStatus: Record<string, string> = {pending: "未决定", decided: "决定已登记", returning: "已领取，送达待核对", returned: "已写入适配器连接"};
let stateSequence = 0;
const permissionRequests = ref(new Set<string>());
const accepting = computed(() => state.value?.attempts.filter(a => a.open) || []);
const active = computed(() => ["starting", "running"].includes(state.value?.status || ""));
const ready = computed(() => !sid.value || state.value?.status === "ready");
const canStart = computed(() => sid.value || workflow.value || opts.value?.runners.some(r => r.id === runner.value && r.installed));
let socket: AcpConnection | undefined, timer: ReturnType<typeof setTimeout> | undefined, disposed = false, cursor = 0;
const message = (cause: unknown) => cause instanceof Error ? cause.message : String(cause);
watch(accepting, list => { if (!list.some(a => a.attemptId === selected.value)) selected.value = ""; });
watch(workflow, id => { cwd.value = opts.value?.workflows.find(w => w.id === id)?.cwd || opts.value?.cwd || ""; });

function stepStatus(status: string) {
  if (["degraded", "failed", "stopped"].includes(state.value?.status || "")) {
    if (status === "running") return "待核对";
    if (status === "pending") return "未开始";
  }
  return statusText(status);
}

async function read<T>(url: string): Promise<T> {
  const response = await host.request(url, { method: "GET" });
  const value = await response.json();
  if (!response.ok) throw new Error(value.error?.message || "读取任务信息失败");
  return value as T;
}

function applyState(view: State) {
  if (state.value?.runId !== view.runId) moreFiles.value = [];
  if (!moreFiles.value.length) nextFile.value = view.nextFile ?? null;
  else if (state.value?.resultCount !== view.resultCount && nextFile.value === null)
    nextFile.value = view.files.length + moreFiles.value.length;
  state.value = view;
}
const sessionPath = () => "/api/acp/sessions/" + encodeURIComponent(sid.value);
async function loadFiles() {
  const run = state.value?.runId, offset = nextFile.value;
  if (!run || offset === null || loadingFiles.value) return;
  loadingFiles.value = true;
  try {
    const page = await read<Pick<State, "files" | "nextFile">>(sessionPath() + "/files?" + new URLSearchParams({run_id: run, offset: String(offset)}));
    if (run === state.value?.runId) { moreFiles.value.push(...page.files); nextFile.value = page.nextFile ?? null; }
  } catch (cause) { error.value = message(cause); }
  finally { loadingFiles.value = false; }
}
async function loadReceipts(older = false) {
  if (loadingReceipts.value) return;
  loadingReceipts.value = true;
  try {
    const page = await read<{receipts: Receipt[]; before: number | null}>(sessionPath() + "/permissions" + (older ? "?before=" + before.value : ""));
    receipts.value = older ? [...(receipts.value || []), ...page.receipts] : page.receipts;
    before.value = page.before;
  } catch (cause) { error.value = message(cause); }
  finally { loadingReceipts.value = false; }
}

async function connect() {
  if (disposed) return;
  clearTimeout(timer);
  socket?.close();
  connected.value = false;
  permissionRequests.value = new Set();
  const url = new URL(projectApi("/api/acp", project), host.currentUrl());
  url.protocol = url.protocol === "https:" ? "wss:" : "ws:";
  const client = new AcpConnection(url, (method, params, id) => {
    if (client !== socket || disposed) return;
    if (method === "_workbench/state") {
      const revision = ++stateSequence;
      if (params.fetchSnapshot) {
        void read<State>(sessionPath()).then(view => {
          if (!disposed && socket === client && revision === stateSequence) applyState(view);
        }).catch(cause => { if (!disposed && socket === client) error.value = message(cause); });
      } else applyState(params as unknown as State);
    } else if (method === "session/update") {
      const seq = (params._meta as {workbench: {seq: number}})?.workbench?.seq;
      const line = (params.update as {content?: {text?: string}})?.content?.text;
      if (seq > cursor && line) { cursor = seq; events.value.push({seq, text: line.trimEnd()}); }
    } else if (method === "session/request_permission" && id) permissionRequests.value.add(id);
    else if (method === "_workbench/control_error") {
      error.value = String(params.message);
      if (id) permissionRequests.value.add(id);
    } else if (method === "_workbench/permission_decision" && receipts.value) {
      void loadReceipts();
    }
  }, () => {
    if (client !== socket || disposed) return;
    connected.value = false;
    if (sid.value) timer = setTimeout(() => { void reconnect(); }, 2000);
  });
  socket = client;
  await client.request("initialize", { protocolVersion: 1, clientCapabilities: {} });
  if (sid.value) await client.request("session/load", { sessionId: sid.value, cwd: cwd.value, mcpServers: [], _meta: {workbench: {after: cursor, runId: state.value?.runId}} });
  if (client === socket && !disposed) { connected.value = true; error.value = ""; }
}
async function reconnect() {
  if (connecting.value || disposed) return;
  connecting.value = true;
  try {
    if (!opts.value) {
      opts.value = await read<Options>("/api/acp");
      cwd.value = opts.value.cwd;
      if (!opts.value.runners.some(r => r.id === runner.value && r.installed)) {
        runner.value = opts.value.runners.find(r => r.installed)?.id || "";
      }
    }
    if (sid.value) applyState(await read<State>(sessionPath()));
    if (state.value?.cwd) cwd.value = state.value.cwd;
    await connect();
  } catch (cause) { if (!disposed) error.value = message(cause); }
  finally { connecting.value = false; }
}
onMounted(reconnect);
onScopeDispose(() => { disposed = true; clearTimeout(timer); socket?.close(); previewRequest?.abort(); });

async function start() {
  if (!socket || !goal.value.trim() || busy.value) return;
  busy.value = true; error.value = "";
  try {
    if (!sid.value) {
      const choice = workflow.value ? { workspace: workflow.value } : { runner: runner.value, model: model.value.trim() || undefined };
      const result = await socket.request("session/new", { cwd: cwd.value, mcpServers: [], _meta: {workbench: choice} });
      sid.value = String(result.sessionId);
      host.navigate("/tasks/session?id=" + encodeURIComponent(sid.value), "replace");
    }
    await socket.request("session/prompt", { sessionId: sid.value, prompt: [{ type: "text", text: goal.value }] });
  } catch (cause) { error.value = message(cause); }
  finally { busy.value = false; }
}
async function steer() {
  if (!extra.value.trim() || !socket || sending.value) return;
  sending.value = true;
  try {
    await socket.request("_workbench/steer", { sessionId: sid.value, runId: state.value?.runId, attemptId: selected.value, prompt: [{type: "text", text: extra.value}] });
    extra.value = ""; error.value = "";
  } catch (cause) { error.value = message(cause); }
  finally { sending.value = false; }
}
function answer(id: string, option: string) {
  if (!connected.value || !permissionRequests.value.has(id)) return;
  socket?.answer(id, option);
  permissionRequests.value.delete(id);
}
async function cancel() {
  try { await socket?.request("_workbench/cancel", {sessionId: sid.value, runId: state.value?.runId}); }
  catch (cause) { error.value = message(cause); }
}
async function checkExecution() {
  if (!connected.value || !socket || !state.value?.runId || reconciling.value) return;
  reconciling.value = true;
  try {
    await socket.request("_workbench/reconcile", {sessionId: sid.value, runId: state.value.runId});
    error.value = "";
  } catch (cause) { error.value = message(cause); }
  finally { reconciling.value = false; }
}
function closePreview() {
  previewRequest?.abort();
  preview.value = undefined;
}
async function showResult(file: Delivery) {
  closePreview();
  const request = new AbortController();
  previewRequest = request;
  preview.value = {file};
  try {
    const response = await host.request(file.url, {method: "GET", signal: request.signal});
    if (!response.ok) throw new Error("读取已接纳的文件失败（HTTP " + response.status + "）");
    const body = await response.text();
    if (!request.signal.aborted) preview.value = {file, body};
  } catch (cause) {
    if (!request.signal.aborted) preview.value = {file, error: message(cause)};
  }
}
</script>

<template>
  <AppBar/><main class="shell directory session"><PageCrumb label="任务会话"/>
    <header class="page-head"><div><h1>{{ sid ? "任务会话" : "新建 ACP 任务" }}</h1><p v-if="sid" class="meta">{{sid}}</p></div>
      <CenterLink href="/tasks">返回任务</CenterLink></header>
    <p v-if="error" role="alert">{{error}}</p>
    <p v-if="connecting" role="status">正在连接任务会话…</p>
    <p v-else-if="!connected">会话连接已断开。 <UiButton @click="reconnect">重新连接</UiButton></p>
    <form v-if="ready && opts" class="panel form" @submit.prevent="start">
      <template v-if="!sid">
        <label>工作流<select v-model="workflow"><option value="">通用任务</option><option v-for="w in opts?.workflows" :key="w.id" :value="w.id">{{w.name}}</option></select></label>
        <label>资料目录<input v-model="cwd" required :readonly="!!workflow"/></label>
        <div v-if="!workflow" class="choices">
          <label>执行工具<select v-model="runner"><option v-for="r in opts?.runners" :key="r.id" :value="r.id" :disabled="!r.installed">{{r.id}}{{r.installed ? "" : "（未安装）"}}</option></select></label>
          <label>模型<input v-model="model" placeholder="使用适配器默认模型"/></label>
        </div>
      </template>
      <label>任务目标<textarea v-model="goal" rows="4" required maxlength="16000"/></label>
      <p v-if="opts && !canStart" role="status">本机缺少可用的 ACP 适配器。</p>
      <UiButton type="submit" variant="primary" :disabled="busy || !connected || !canStart || !goal.trim()">开始执行</UiButton>
    </form>
    <section v-if="state && !ready" class="panel form">
      <header><h2>{{statusText(state.status)}}</h2><UiButton v-if="active" :disabled="!connected" @click="cancel">取消执行</UiButton></header>
      <p v-if="state.goal">{{state.goal}}</p>
      <p class="meta">资料目录 <code aria-label="任务资料目录">{{state.cwd}}</code></p>
      <p v-if="state.reason" role="status">{{state.reason}}</p>
      <div v-if="state.status==='degraded'">
        <p>任务宿主已退出。可以核对这个 Run 已保存的执行回执和交付文件。</p>
        <UiButton :disabled="!connected || reconciling" @click="checkExecution">核对执行记录</UiButton>
      </div>
      <div v-if="state.unconfirmedAttempts?.length" role="status">以下 Attempt 的副作用待核对
        <ul><li v-for="id in state.unconfirmedAttempts" :key="id"><code>{{id}}</code></li></ul>
      </div>
      <div v-if="state.steps?.length"><h3>执行步骤</h3><ul class="steps">
        <li v-for="step in state.steps" :key="step.stageId+'/'+step.stepId">
          <strong>{{step.stageId}} / {{step.stepId}}</strong>
          <span>{{step.runner}}<template v-if="step.models.length"> · {{step.models.join("、")}}</template></span>
          <span>{{stepStatus(step.status)}}</span>
        </li>
      </ul></div>
      <div v-if="state.decisions?.length"><h3>任务补充要求</h3><ol><li v-for="item in state.decisions" :key="item.version">{{item.text}}</li></ol></div>
      <form v-if="active" class="form" @submit.prevent="steer">
        <label>作用范围<select v-model="selected"><option value="">整个任务及后续步骤</option><option v-for="a in accepting" :key="a.attemptId" :value="a.attemptId">{{a.stageId}} / {{a.stepId}} · {{a.runner}} {{a.model}} · {{a.attemptId}}</option></select></label>
        <label>补充要求<textarea v-model="extra" rows="2" maxlength="2000"/></label>
        <p class="meta" v-if="selected">{{accepting.find(a=>a.attemptId===selected)?.steering ? "适配器支持在当前回合插入要求" : "补充要求将在当前回合结束后发送"}}</p>
        <UiButton type="submit" :disabled="!connected || sending || !extra.trim()">发送补充要求</UiButton>
      </form>
      <template v-for="a in state.attempts" :key="a.attemptId">
        <div v-for="p in a.permissions.filter(p=>permissionRequests.has(p.id) && p.answer===undefined)" :key="p.id"><h3>权限请求</h3><pre>{{p.title}}</pre>
          <UiButton v-for="o in p.options" :key="o.optionId" :disabled="!connected" @click="answer(p.id,o.optionId)">{{o.name}}</UiButton></div>
      </template>
      <UiButton :disabled="loadingReceipts" @click="loadReceipts(false)">{{receipts ? "刷新权限回执" : "查看权限回执"}}</UiButton>
      <div v-if="receipts"><p v-if="!receipts.length">本会话没有权限回执。</p>
        <details v-for="p in receipts" :key="p.id"><summary>{{receiptStatus[p.status]}} · {{p.id}}</summary>
          <p>Run {{p.runId}} · Attempt {{p.attemptId}}</p><pre>{{p.title}}</pre>
          <p v-if="p.answer!==undefined">决定 · {{p.answer===null ? "取消" : p.options.find(o=>o.optionId===p.answer)?.name}} {{p.answer}}</p>
        </details>
        <UiButton v-if="before!==null" :disabled="loadingReceipts" @click="loadReceipts(true)">更早的权限回执</UiButton>
      </div>
      <div v-if="state.files.length"><h3>已接纳的交付文件</h3><ul class="files">
        <li v-for="f in [...state.files, ...moreFiles]" :key="f.attemptId+f.url">
          <span>{{f.name}} · {{f.stageId}} / {{f.stepId}}</span>
          <UiButton v-if="!f.external && f.name==='result.md'" @click="showResult(f)">查看正文</UiButton>
          <a v-if="f.external" :href="f.url" target="_blank" rel="noopener noreferrer">打开链接</a>
          <a v-else :href="f.url" :download="f.name">下载</a>
        </li>
      </ul><UiButton v-if="nextFile!==null" :disabled="loadingFiles" @click="loadFiles">更多交付文件</UiButton></div>
      <section v-if="preview" class="result-preview" aria-label="交付正文">
        <header><h3>{{preview.file.name}} · {{preview.file.stageId}} / {{preview.file.stepId}}</h3><UiButton @click="closePreview">关闭正文</UiButton></header>
        <p v-if="preview.error" role="alert">{{preview.error}}</p>
        <pre v-else-if="preview.body!==undefined">{{preview.body}}</pre><p v-else role="status">正在读取交付文件…</p>
      </section>
    </section>
    <section v-if="events.length" class="panel form"><h2>执行记录</h2><ol><li v-for="event in events" :key="event.seq">{{event.text}}</li></ol></section>
  </main>
</template>
<style scoped>
.session { max-width: 860px; }
.session .panel { padding: 22px; margin-block: 16px; }
.form, .form label { display: grid; gap: 8px; }
.form { gap: 14px; }
.form header, .choices { display: flex; align-items: center; gap: 16px; flex-wrap: wrap; }
.choices label { flex: 1; }
.form input, .form select, .form textarea { width: 100%; padding: 8px; font: inherit; }
.form button { justify-self: start; }
.form ol { white-space: pre-wrap; overflow-wrap: anywhere; padding-inline-start: 1.5rem; }
.form pre { white-space: pre-wrap; overflow-wrap: anywhere; }
.steps, .files { list-style: none; padding: 0; }
.steps li, .files li { display: flex; gap: 12px; align-items: center; flex-wrap: wrap; padding-block: 6px; }
.result-preview { min-width: 0; }
.result-preview pre { max-height: 55vh; overflow: auto; }
</style>

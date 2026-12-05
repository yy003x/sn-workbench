<script setup lang="ts">
import { computed, onScopeDispose, ref, shallowRef, useTemplateRef, watch } from "vue";
import UiButton from "../components/ui-button.vue";
import ConfirmDialog from "../components/confirm-dialog.vue";
import RecentLinks from "../components/recent-links.vue";
import { statusText, statusTone } from "./task-status.ts";
import { runners, validDraft } from "./design-draft.ts";
import type { Design } from "../../design-draft.ts";
import type { RecentTasks } from "./recent-tasks.ts";
import { taskLink } from "../../web-routes.ts";
import { useCenterHost } from "../host.ts";
import { isObject, readCenter, requestJson } from "../services/center-client.ts";

// 任务面板：不经模型的查询与操作。写操作由中心生成确认卡（冻结目标、输入与运行实例），确认后中心复核再提交；
// 未配置模型时仍可使用。对话中的任务操作由 Agent 工具和会话里的确认卡负责。
type Card = { ticket: string; operationId: string; workspace: string; serviceName: string; taskId: string | null; op: "start" | "stop" | "continue"; input?: string; basis: Record<string, unknown> };
type Pending = { card: Card; title: string; note: string; label: string; used: boolean };
type Task = { taskId: string; status: string; updatedAt?: string; observation?: "unavailable" };
type StatusData = { task: { taskId?: string; runId?: string; status: string; issues?: Array<Record<string, unknown>>; stageRuns?: Array<{ stageId: string; status: string; steps?: Array<{ status: string }> }>;
  actions?: Record<string, { allowed?: boolean; reason?: string }> }; execution?: { node?: unknown } };
type ResultData = { taskId?: string; runId?: string; status?: string; complete?: boolean; availability?: string; page: number; totalPages: number;
  results: Array<{ stageId?: string; stepId?: string; summary?: string; artifacts?: Array<{ url: string; label?: string }> }> };
const props = defineProps<{ workspace: string | null; taskId: string | null; releases: string[]; recent: RecentTasks }>();
const emit = defineEmits<{ "update:taskId": [id: string | null]; toast: [message: string] }>();
const host = useCenterHost(), lifetime = new AbortController();
onScopeDispose(() => lifetime.abort());
const busy = ref(false), error = ref(""), input = ref(""), help = ref("");
const list = shallowRef<{ tasks: Task[]; total: number; page: number; totalPages: number } | null>(null);
const status = shallowRef<StatusData | null>(null), result = shallowRef<ResultData | null>(null);
const designs = new Map<string, Design>(), design = shallowRef<Design | null>(null);
const unknownStarts = ref(new Set<string>()), submitting = new Set<string>();
const startKey = (workspace: string) => "pi-expert.pending-start." + workspace;
function setStartLock(workspace: string, locked: boolean) {
  if (locked) unknownStarts.value.add(workspace); else unknownStarts.value.delete(workspace);
  try { if (locked) host.writeLocal(startKey(workspace), "1"); else host.removeLocal(startKey(workspace)); }
  catch { /* 浏览器未提供存储时，本页仍保留锁。 */ }
}
let generation = 0;
const pending = shallowRef<Pending | null>(null), cardError = ref("");
const cardDialog = useTemplateRef("cardDialog");

const api = (path: string, body: Record<string, unknown>) => readCenter(host, path, body, lifetime.signal);
const ws = (operation: string, body: Record<string, unknown>) => api("/api/task-panel/" + encodeURIComponent(props.workspace!) + "/" + operation, body);
const message = (cause: unknown) => cause instanceof Error ? cause.message : String(cause);
async function perform(action: () => Promise<void>, prefix = "") {
  if (busy.value) return;
  const current = generation;
  busy.value = true; error.value = "";
  try { await action(); } catch (cause) { if (current === generation && !lifetime.signal.aborted) error.value = prefix + message(cause); }
  finally { if (current === generation) busy.value = false; }
}
const select = (id: string | null) => emit("update:taskId", id);

async function listTasks(page = 1) {
  const current = generation, workspace = props.workspace!;
  const data = await ws("list", { page, pageSize: 20 });
  if (current !== generation) return;
  if (!Array.isArray(data.tasks)) throw new Error("任务列表格式无效");
  list.value = { tasks: data.tasks as Task[], total: Number(data.total ?? data.tasks.length), page: Number(data.page ?? page), totalPages: Number(data.totalPages ?? 1) };
  if (!submitting.has(workspace)) setStartLock(workspace, false);
}
async function loadStatus() {
  const current = generation, workspace = props.workspace!, taskId = props.taskId!;
  const data = await ws("status", { taskId }) as unknown as StatusData;
  if (current !== generation) return;
  if (!isObject(data.task) || (data.task.taskId && data.task.taskId !== taskId)) throw new Error("任务身份不匹配");
  if (result.value && (result.value.runId !== data.task.runId || result.value.status !== data.task.status)) result.value = null;
  status.value = data;
  props.recent.remember(workspace, taskId);
}
async function loadResult(page = 1) {
  const current = generation, taskId = props.taskId!;
  const data = await ws("result", { taskId, page, pageSize: 20 }) as unknown as ResultData;
  if (current !== generation) return;
  if (!Array.isArray(data.results) || (data.taskId && data.taskId !== taskId)) throw new Error("结果格式或任务身份不匹配");
  if (status.value && (status.value.task.runId !== data.runId || status.value.task.status !== data.status)) status.value = null;
  result.value = data;
}
// 已发布版本的阶段结构来自中心保存的 design.json；读取失败只影响展示。
async function loadDesign(workspace: string) {
  if (!props.releases.includes(workspace)) { design.value = null; return; }
  if (!designs.has(workspace)) {
    try { const loaded = await api("/api/designer/load", { release: workspace }); if (validDraft(loaded.draft)) designs.set(workspace, loaded.draft); }
    catch { return; }
  }
  if (props.workspace === workspace) design.value = designs.get(workspace) ?? null;
}
// 切换前由页面通过 hasInput 询问是否放弃未提交的输入；切换后清空，避免误提交到新 Workspace。
defineExpose({ hasInput: () => Boolean(input.value.trim()), setInput: (value:string) => { input.value=value; } });
watch(() => props.workspace, workspace => {
  list.value = null; status.value = null; result.value = null; error.value = ""; help.value = ""; design.value = null;
  input.value = "";
  if (!workspace) return;
  try { if (host.readLocal(startKey(workspace))) unknownStarts.value.add(workspace); } catch { /* 本页仍可核对任务。 */ }
  void loadDesign(workspace);
  // 输入用法只作提示；服务未运行或未声明时忽略。
  void ws("help", {}).then(data => {
    const usage = isObject(data.expert) ? data.expert.inputUsage : undefined;
    if (props.workspace === workspace && typeof usage === "string") help.value = usage;
  }, () => {});
}, { immediate: true });
watch(() => [props.workspace, props.taskId] as const, ([workspace, taskId]) => {
  generation++; busy.value = false; error.value = ""; status.value = null; result.value = null; list.value = null;
  if (pending.value) cardDialog.value?.close();
  if (workspace && taskId) void perform(loadStatus, "查询失败，不代表任务失败。");
}, { immediate: true });

// 已发布版本按设计顺序列出全部阶段；其它 Workspace 只能展示状态接口返回的阶段。
function observedRunners(root: unknown) {
  const found = new Map<string, string>();
  const visit = (item: unknown, stageId: string | null) => {
    if (!isObject(item)) return;
    const stage = item.kind === "stage" && typeof item.id === "string" ? item.id : stageId;
    if (stage && typeof item.runner === "string" && !found.has(stage)) found.set(stage, item.runner);
    for (const child of Array.isArray(item.children) ? item.children : []) visit(child, stage);
  };
  visit(root, null);
  return found;
}
const stages = computed(() => {
  const progress = new Map((status.value?.task.stageRuns ?? []).map(stage => [stage.stageId, stage]));
  const observed = observedRunners(status.value?.execution?.node);
  const rows = design.value ? design.value.stages.map(stage => ({ id: stage.id, name: stage.name ?? stage.id, runner: stage.runner as string | undefined, run: progress.get(stage.id) }))
    : [...progress.values()].map(run => ({ id: run.stageId, name: run.stageId, runner: observed.get(run.stageId), run }));
  return rows.map(row => {
    const done = row.run?.steps?.filter(step => step.status === "succeeded").length ?? 0;
    return { ...row, label: row.run ? statusText(row.run.status) + (row.run.steps?.length ? "，步骤 " + done + "/" + row.run.steps.length : "") : status.value ? "未开始" : "待查询",
      tone: statusTone(row.run?.status ?? ""), active: Boolean(row.run && ["running", "finalizing"].includes(row.run.status)) };
  });
});
const allowed = (op: "stop" | "continue") => status.value?.task.actions?.[op];
function publicArtifact(artifact: { url: string; label?: string }) {
  try { const url = new URL(artifact.url); return ["http:", "https:"].includes(url.protocol) ? { href: url.href, label: artifact.label || url.href } : null; }
  catch { return null; }
}
const recentLinks = computed(() => props.recent.tasks.value.map(({ workspace, taskId }) => ({ label: workspace + " / " + taskId, href: taskLink(workspace, taskId) })));

const sources: Record<string, string> = { selected: "你选中了该任务", choice: "你从候选中选择了该任务", button: "你点击了「确认并启动」" };
const clock = (iso: unknown) => typeof iso === "string" ? new Date(iso).toLocaleTimeString("zh-CN", { hour: "2-digit", minute: "2-digit", hour12: false }) : "";
// 确认卡只写程序查询到的事实依据；确认后中心还会重新核对，不调用模型。
function basisText(card: Card) {
  const basis = card.basis, how = sources[String(basis.source)] ?? "页面操作";
  const fact = basis.checkedAt ? "，" + clock(basis.checkedAt) + " 查询到 runId=" + basis.runId + "、状态为" + statusText(String(basis.status)) : "";
  return "依据：" + how + fact + "。";
}
const prepare = (op: "start" | "stop" | "continue") => perform(async () => {
  const workspace = props.workspace!, current = generation;
  if (op === "start" && unknownStarts.value.has(workspace)) throw new Error("请先核对已有任务");
  const card = await api("/api/designer/prepare", op === "start" ? { op, workspace, input: input.value.trim(), source: "button" } : { op, workspace, taskId: props.taskId, source: "selected" }) as unknown as Card;
  if (current !== generation) {
    await api("/api/designer/dismiss", { ticket: card.ticket, workspace, taskId: card.taskId });
    return;
  }
  if (card.op !== op || card.workspace !== workspace || card.taskId !== (op === "start" ? null : props.taskId)) throw new Error("确认卡与当前目标不一致，请重新操作。");
  const label = op === "start" ? "启动" : op === "stop" ? "停止" : "继续";
  const service = "使用服务 " + card.serviceName + "，如未运行将先启动服务。";
  const note = op === "start"
    ? `启动 ${workspace}\n${basisText(card)}以下是将提交的完整输入：\n\n${card.input}\n\n${service}启动 runner 可能产生模型费用。`
    : `${label} ${workspace} / ${card.taskId}\n${basisText(card)}\n确认后中心会重新核对运行实例和状态，有变化则不提交。`;
  pending.value = { card, title: label + "任务", note, label: "确认" + label, used: false };
  cardError.value = "";
  cardDialog.value?.open();
});
async function confirmCard() {
  const current = pending.value;
  if (!current || current.used || busy.value) return;
  current.used = true; busy.value = true; cardError.value = "";
  const { card } = current, label = card.op === "start" ? "启动" : card.op === "stop" ? "停止" : "继续";
  const target = generation;
  let known = false;
  if (card.op === "start") { submitting.add(card.workspace); setStartLock(card.workspace, true); }
  try {
    const { response, data: reply } = await requestJson(host, "/api/designer/confirm", { ticket: card.ticket, workspace: props.workspace, taskId: card.op === "start" ? null : props.taskId }, lifetime.signal);
    if (isObject(reply) && isObject(reply.error) && reply.error.operationId === card.operationId && reply.error.outcome === "rejected") {
      known = true;
      throw new Error(String(reply.error.message));
    }
    if (!response.ok || !isObject(reply) || reply.operationId !== card.operationId) throw new Error("缺少本次操作的回执");
    const receipt = isObject(reply.receipt) ? reply.receipt : null;
    known = reply.outcome === "refused";
    if (reply.outcome === "refused") throw new Error("manager 未受理" + label + "请求（HTTP " + reply.status + "）。" + (isObject(receipt?.error) ? String(receipt.error.message ?? "") : ""));
    if (reply.outcome !== "accepted" || (card.op === "start" && typeof receipt?.taskId !== "string")) {
      known = false;
      throw new Error("受理情况未知（HTTP " + reply.status + "），请先查看任务列表或进度核对，不要重复提交。");
    }
    known = true;
    if (target !== generation) return;
    if (reply.recorded === false) emit("toast", "请求已受理，但操作记录写入失败");
    cardDialog.value?.close();
    if (card.op === "start") { input.value = ""; emit("toast", "已受理 " + receipt!.taskId); select(String(receipt!.taskId)); }
    else { emit("toast", label + "请求已受理"); busy.value = false; await perform(loadStatus, "查询失败，不代表任务失败。"); }
  } catch (cause) {
    if (target === generation) cardError.value = known ? message(cause) : "受理情况未知，请先查看任务列表或进度核对，不要重复提交。";
  } finally {
    if (card.op === "start") { submitting.delete(card.workspace); if (known) setStartLock(card.workspace, false); }
    if (target === generation) busy.value = false;
  }
}
// 未确认就关闭时由中心作废票据并记为取消。
function closeCard() {
  const current = pending.value;
  pending.value = null;
  if (!current || current.used) return;
  void api("/api/designer/dismiss", { ticket: current.card.ticket, workspace: props.workspace, taskId: current.card.taskId }).catch(() => {});
  emit("toast", "已取消，本次未提交");
}
</script>

<template>
  <section class="task-panel" aria-label="任务">
    <p v-if="!workspace" class="hint pad">选择 Workspace 或已发布流程后，可以在这里查看任务、查看交付物、停止或继续，以及启动新任务。</p>
    <template v-else>
      <header class="side-head">
        <div class="side-title"><h2>{{ taskId ?? "新任务" }}</h2>
          <span v-if="status" class="tag" :class="statusTone(status.task.status)">{{ statusText(status.task.status) }}</span></div>
        <p class="meta"><span>{{ design?.title || workspace }}</span></p>
        <div class="actions">
          <UiButton :disabled="busy" @click="perform(() => listTasks(), '查询失败，不代表任务失败。')">已有任务</UiButton>
          <UiButton v-if="taskId" :disabled="busy" @click="select(null)">新任务</UiButton>
        </div>
      </header>
      <p v-if="error" class="form-error pad" role="alert">{{ error }}</p>
      <section v-if="list" class="task-card pad" aria-label="任务列表">
        <h3>共 {{ list.total }} 个任务</h3>
        <div v-for="task in list.tasks" :key="task.taskId" class="run-actions">
          <button type="button" class="btn quiet" :disabled="busy" @click="select(task.taskId); list = null">{{ task.taskId }}</button>
          <span class="hint">{{ statusText(task.observation ?? task.status) }}{{ task.updatedAt ? " · " + task.updatedAt : "" }}</span>
        </div>
        <div v-if="list.totalPages > 1" class="run-actions">
          <UiButton v-if="list.page > 1" variant="text" :disabled="busy" @click="perform(() => listTasks(list!.page - 1))">上一页</UiButton>
          <span class="hint">第 {{ list.page }} 页 / 共 {{ list.totalPages }} 页</span>
          <UiButton v-if="list.page < list.totalPages" variant="text" :disabled="busy" @click="perform(() => listTasks(list!.page + 1))">下一页</UiButton>
        </div>
      </section>

      <template v-if="taskId">
        <div class="run-actions pad">
          <UiButton variant="text" :disabled="busy" @click="perform(loadStatus, '查询失败，不代表任务失败。')">刷新进度</UiButton>
          <UiButton variant="text" :disabled="busy" @click="perform(() => loadResult(), '查询失败，不代表任务失败。')">查看交付物</UiButton>
          <UiButton variant="text" :disabled="busy || allowed('stop')?.allowed === false" :title="allowed('stop')?.reason" @click="prepare('stop')">停止</UiButton>
          <UiButton variant="text" :disabled="busy || allowed('continue')?.allowed === false" :title="allowed('continue')?.reason" @click="prepare('continue')">继续</UiButton>
        </div>
        <ol v-if="stages.length" class="stages task-stages">
          <li v-for="(row, index) in stages" :key="row.id" class="stage" :class="{ 'is-active': row.active }">
            <span class="num">{{ String(index + 1).padStart(2, "0") }}</span>
            <div class="stage-content"><div class="stage-summary">
              <span class="stage-name">{{ row.name }}</span><span v-if="row.runner" class="runner">{{ runners.get(row.runner) ?? row.runner }}</span>
              <span class="result tag" :class="row.tone">{{ row.label }}</span>
            </div></div>
          </li>
        </ol>
        <p v-else class="hint pad">{{ status ? "当前没有可展示的阶段进度。" : "正在查询进度…" }}</p>
        <div v-if="status" class="task-card pad">
          <p v-for="(issue, index) in status.task.issues ?? []" :key="index">{{ [issue.stageId, issue.stepId, issue.code, issue.reason].filter(Boolean).join(" · ") }}</p>
          <details><summary>进度 JSON</summary><pre>{{ JSON.stringify(status, null, 2) }}</pre></details>
        </div>
        <div v-if="result" class="task-card pad">
          <p>{{ result.availability === "not-declared" ? "未声明公开结果" : result.status === "succeeded" && result.complete === true ? "结果已完成" : "未完成／中间结果" }}</p>
          <template v-for="(item, index) in result.results" :key="index">
            <p>{{ [item.stageId, item.stepId, item.summary].filter(Boolean).join(" · ") }}</p>
            <p v-for="(artifact, at) in (item.artifacts ?? []).map(publicArtifact).filter(Boolean)" :key="at"><a class="link" :href="artifact!.href" target="_blank" rel="noopener noreferrer">{{ artifact!.label }}</a></p>
          </template>
          <div v-if="result.totalPages > 1" class="run-actions">
            <UiButton v-if="result.page > 1" variant="text" :disabled="busy" @click="perform(() => loadResult(result!.page - 1))">上一页</UiButton>
            <span class="hint">第 {{ result.page }} 页 / 共 {{ result.totalPages }} 页</span>
            <UiButton v-if="result.page < result.totalPages" variant="text" :disabled="busy" @click="perform(() => loadResult(result!.page + 1))">下一页</UiButton>
          </div>
          <details><summary>结果 JSON</summary><pre>{{ JSON.stringify(result, null, 2) }}</pre></details>
        </div>
      </template>
      <form v-else class="task-new pad" @submit.prevent="prepare('start')">
        <label class="field"><span>任务输入</span>
          <textarea v-model="input" rows="6" maxlength="16000" :disabled="busy" placeholder="写明任务目标、材料与交付要求；提交前会请你确认完整输入"></textarea></label>
        <p v-if="help" class="field-note">输入用法：{{ help }}</p>
        <p v-if="unknownStarts.has(workspace)" class="field-note">上一次启动的受理情况未知，请先查看「已有任务」核对，再决定是否重新提交。</p>
        <div class="actions"><UiButton variant="primary" type="submit" :disabled="busy || !input.trim() || unknownStarts.has(workspace)">确认并启动</UiButton></div>
      </form>
    </template>
    <div class="pad"><RecentLinks title="最近查看的任务" :items="recentLinks" :busy="busy" /><p v-if="recent.warning.value" class="hint">{{ recent.warning.value }}</p></div>
    <ConfirmDialog ref="cardDialog" :busy="busy" title-id="card-title" :title="pending?.title ?? '请确认'" close-label="关闭确认" error-id="card-error" :error="cardError"
      action-id="confirm-card" :action-label="pending?.label ?? '确认'" :blocked="pending?.used" @confirm="confirmCard" @close="closeCard">
      <p class="body-note card-note">{{ pending?.note }}</p>
    </ConfirmDialog>
  </section>
</template>

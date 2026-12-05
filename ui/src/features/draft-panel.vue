<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref, shallowRef, useTemplateRef, watch } from "vue";
import UiButton from "../components/ui-button.vue";
import UiIcon from "../components/ui-icon.vue";
import ConfirmDialog from "../components/confirm-dialog.vue";
import StageTimeline from "./stage-timeline.vue";
import { same, useDesignDraft, validDraft, type ChangeField } from "./design-draft.ts";
import type { Design } from "../../design-draft.ts";
import type { AgentSessionState } from "./agent-session.ts";
import type { SavedDrafts } from "./saved-drafts.ts";
import { useCenterHost } from "../host.ts";
import { CenterResponseError, requestJson } from "../services/center-client.ts";

// 编排会话的流程草稿：画布展示会话产物 draft。手改的内容先只存在本浏览器，发送消息、保存或发布前再同步给会话；
// 同步按修订号检测 Agent 的同期修改，冲突时由用户决定保留哪一版。「保存草稿」才写入中心的草稿列表。
type DraftValue = { design: Design | null; baseline: Design | null; release: string | null; savedId: string | null };
type LocalEdit = { base: number | null; design: Design };
const props = defineProps<{ agent: AgentSessionState; saved: SavedDrafts; releases: string[] }>();
const emit = defineEmits<{ toast: [message: string]; published: [release: string]; openSaved: [id: string]; refreshReleases: [] }>();
const host = useCenterHost(), lifetime = new AbortController();
onScopeDispose(() => lifetime.abort());

const sessionId = computed(() => props.agent.session.value?.id ?? null);
const artifact = computed(() => props.agent.artifacts.value.draft ?? null);
const value = computed<DraftValue>(() => (artifact.value?.value as DraftValue | undefined) ?? { design: null, baseline: null, release: null, savedId: null });
const local = shallowRef<LocalEdit | null>(null);
const busy = ref(false), error = ref(""), conflict = ref(""), publishUnknown = ref(false), publishError = ref("");
const pick = ref(""), source = ref(""), sourceError = ref("");
const publishDialog = useTemplateRef("publishDialog");
const reviewed = shallowRef<{ id: string; revision: number; rows: Array<[string, string]> } | null>(null);
let editBase: number | null | undefined, conflictRevision: number | null = null;
const design = useDesignDraft();
const draft = computed(() => design.state.draft);
const published = computed(() => design.published.value);
const storageKey = (id: string) => "pi-expert.chat-draft." + id + ".v1";

function storeLocal(next: LocalEdit | null) {
  local.value = next;
  const id = sessionId.value;
  if (!id) return;
  try { if (next) host.writeLocal(storageKey(id), JSON.stringify(next)); else host.removeLocal(storageKey(id)); }
  catch { error.value = "浏览器存储不可用，未同步的修改只保留在本页。"; }
}
function loadLocal() {
  editBase = undefined; sourceError.value = ""; reviewed.value = null; publishDialog.value?.close();
  local.value = null; conflict.value = ""; error.value = ""; publishError.value = "";
  const id = sessionId.value;
  if (!id) return;
  try {
    const parsed = JSON.parse(host.readLocal(storageKey(id)) ?? "null");
    if (parsed && validDraft(parsed.design) && (parsed.base === null || Number.isSafeInteger(parsed.base))) local.value = parsed;
  } catch { error.value = "无法读取本浏览器中未同步的草稿修改。"; }
}
let edited: Design | null = null;
watch(sessionId, () => { edited = null; loadLocal(); }, { immediate: true });
// 画布显示本地未同步的修改，否则显示会话中的草稿；与会话一致后清除本地记录。
watch([local, value], () => {
  if (!sourceError.value && local.value && same(local.value.design, value.value.design)) { editBase = undefined; storeLocal(null); return; }
  design.state.draft = local.value?.design ?? value.value.design;
  design.state.baseline = value.value.baseline;
  design.state.publishedRelease = value.value.release;
  if (!sourceError.value && (!design.state.draft || !same(design.state.draft, edited))) source.value = design.state.draft ? JSON.stringify(design.state.draft, null, 2) : "";
}, { immediate: true });
watch(() => props.releases, () => { publishUnknown.value = false; });

function edit(text: string) {
  if (editBase === undefined) editBase = local.value ? local.value.base : artifact.value?.revision ?? null;
  source.value = text;
  let next: unknown;
  try { next = JSON.parse(text); } catch { /* 未输完的 JSON 保留在编辑区。 */ }
  if (!validDraft(next)) { sourceError.value = "编辑中：草稿不是有效的流程 JSON"; return; }
  sourceError.value = "";
  edited = next;
  if (same(next, value.value.design)) { editBase = undefined; storeLocal(null); }
  else storeLocal({ base: editBase, design: next });
}
const message = (cause: unknown) => cause instanceof Error ? cause.message : String(cause);
// 把本地修改写入会话；force 表示用户选择以本地修改覆盖 Agent 的同期修改。
async function sync(force = false): Promise<boolean> {
  if (sourceError.value) { error.value = sourceError.value; return false; }
  const pending = local.value, id = sessionId.value;
  if (!pending || !id) return !pending;
  try {
    await props.agent.changeDraft("draft-edit", { revision: force ? conflictRevision : pending.base, design: pending.design }, id);
    if (id !== sessionId.value || (local.value && pending !== local.value)) return false;
    editBase = undefined; storeLocal(null); conflict.value = "";
    return true;
  } catch (cause) {
    if (id !== sessionId.value) return false;
    if (cause instanceof CenterResponseError && cause.status === 409) {
      conflict.value = "";
      try {
        await props.agent.refreshSession(id);
        if (id === sessionId.value && local.value) {
          conflictRevision = artifact.value?.revision ?? null;
          conflict.value = `中心草稿已更新到第 ${conflictRevision ?? 0} 版，请选择保留哪一版。`;
        }
      } catch (refreshError) { if (id === sessionId.value) error.value = "最新草稿读取失败：" + message(refreshError); }
    }
    else error.value = message(cause);
    return false;
  }
}
function discard() { editBase = undefined; edited = null; storeLocal(null); conflict.value = ""; }
async function perform(action: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true; error.value = "";
  try { await action(); } catch (cause) { error.value = message(cause); } finally { busy.value = false; }
}
// 发送消息前调用：Agent 读取到的是包含手改内容的草稿。
defineExpose({
  async syncBeforeSend() { if (!(await sync())) throw new Error(conflict.value || error.value || "草稿同步失败"); },
});

const save = () => perform(async () => {
  const id = sessionId.value, pending = local.value;
  const revision = pending ? (pending.base ?? 0) + 1 : artifact.value?.revision;
  if (!id || revision === undefined || !(await sync()) || id !== sessionId.value) return;
  try { await props.agent.changeDraft("draft-save", { revision }, id); }
  catch (cause) {
    if (id !== sessionId.value || !(cause instanceof CenterResponseError) || cause.code !== "SAVED_DRAFT_CONFLICT" || !host.confirm("已保存的草稿被修改，请重新载入或将本次编辑另存为副本。现在另存？")) throw cause;
    await props.agent.changeDraft("draft-save", { revision, copy: true }, id);
  }
  await props.saved.refresh();
  emit("toast", "已保存到中心");
});

const describe = (field: ChangeField) => field.label + " " + (field.description ?? [field.before, field.after].filter(item => item !== undefined).join(" → "));
const rows = computed(() => {
  const current = design.state.draft, baseline = design.state.baseline;
  if (!current) return [];
  const list: Array<[string, string]> = [["流程", current.title]];
  if (baseline && current.title !== baseline.title) list.push(["标题", baseline.title + " → " + current.title]);
  if (baseline && !same(baseline.stages.map(stage => stage.id), current.stages.map(stage => stage.id))) list.push(["阶段顺序", current.stages.map(stage => stage.name ?? stage.id).join(" → ")]);
  for (const change of design.changes.value) list.push([change.name, change.fields.map(describe).join("；")]);
  if (!baseline) list.push(["阶段", current.stages.map(stage => stage.name ?? stage.id).join("、")]);
  return list;
});
const openPublish = () => perform(async () => {
  const id = sessionId.value, expected = local.value ? (local.value.base ?? 0) + 1 : artifact.value?.revision;
  if (!id || !(await sync()) || id !== sessionId.value) return;
  if (!artifact.value || artifact.value.revision !== expected) throw new Error("草稿已变更，请重新审阅后发布");
  reviewed.value = { id, revision: expected, rows: rows.value.map(([label, detail]) => [label, detail]) };
  publishError.value = ""; publishDialog.value?.open();
});
async function publish() {
  if (busy.value) return;
  busy.value = true; publishError.value = "";
  try {
    const card = reviewed.value;
    if (!card || card.id !== sessionId.value) throw new Error("请重新审阅要发布的草稿");
    let release: string;
    try {
      const { response, data } = await requestJson(host, "/api/designer/publish", { id: card.id, revision: card.revision }, lifetime.signal);
      const reply = data as { release?: unknown; error?: { message?: unknown; outcome?: unknown } } | null;
      if (reply?.error?.outcome === "rejected") {
        reviewed.value = null;
        let note = String(reply.error.message);
        try { await props.agent.refreshSession(card.id); } catch (cause) { note += "；读取最新草稿失败：" + message(cause); }
        throw Object.assign(new Error(note), { rejected: true });
      }
      if (!response.ok || typeof reply?.release !== "string") throw new Error("发布结果无效");
      release = reply.release;
    } catch (cause) {
      if ((cause as { rejected?: boolean }).rejected) throw cause;
      publishUnknown.value = true;
      throw new Error("发布结果未知，先刷新版本列表核对。");
    }
    publishDialog.value?.close();
    emit("published", release);
    emit("toast", "已发布 " + release);
    await props.agent.refreshSession(card.id);
  } catch (cause) { publishError.value = message(cause); }
  finally { busy.value = false; }
}

const loadRelease = () => perform(async () => {
  const release = pick.value, id = sessionId.value, revision = artifact.value?.revision ?? null;
  if (!release || !id) return;
  if ((local.value || (draft.value && !published.value)) && !host.confirm("载入后将替换当前草稿（已保存的草稿不受影响）。继续？")) return;
  await props.agent.changeDraft("draft-release", { release, revision }, id);
  if (id !== sessionId.value) return;
  discard();
  pick.value = "";
  emit("toast", "已载入该版本；修改后需发布新版本");
});
const importLegacy = () => perform(async () => {
  const { imported, errors } = await props.saved.importLegacy();
  await props.saved.refresh();
  emit("toast", "已导入 " + imported + " 份草稿" + (errors.length ? "，" + errors.length + " 份未导入" : ""));
  if (errors.length) error.value = "未导入的草稿仍保留在本浏览器：" + errors.join("；");
});
const removeSaved = (id: string, title: string) => perform(async () => {
  if (!host.confirm("删除已保存的草稿「" + title + "」？会话中的草稿不受影响。")) return;
  await props.saved.remove(id);
  await props.saved.refresh();
});
const savedTime = (iso: string) => new Date(iso).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
onMounted(() => {
  props.saved.readLegacy();
  void props.saved.refresh().catch(cause => { error.value = "已保存的草稿读取失败：" + message(cause); });
});
</script>

<template>
  <section class="draft-panel" aria-label="流程草稿">
    <p v-if="saved.error.value" class="form-error pad" role="alert">{{ saved.error.value }}</p>
    <p v-if="saved.legacy.value.length" class="side-banner">此浏览器有 {{ saved.legacy.value.length }} 份旧版页面保存的草稿。
      <UiButton variant="text" :disabled="busy" @click="importLegacy">一键导入到中心</UiButton></p>
    <template v-if="sessionId">
      <header class="side-head">
        <div class="side-title">
          <h2>{{ draft?.title ?? "尚无草稿" }}</h2>
          <span class="tag" :class="published ? 'green' : draft ? 'draft' : ''"><UiIcon :name="published ? 'check' : 'issue-draft'" />{{ !draft ? "尚无草稿" : published ? "已发布" : "草稿未发布" }}</span>
        </div>
        <p class="meta">
          <span v-if="value.release" :title="value.release"><UiIcon name="versions" />基于 {{ value.release.slice(0, 13) }}</span>
          <span v-if="design.changes.value.length"><UiIcon name="git-compare" />修改 {{ design.changes.value.length }} 处</span>
          <span v-if="artifact">第 {{ artifact.revision }} 版</span>
          <span v-if="local" class="draft-local">本地修改未同步给 Agent</span>
        </p>
        <div class="actions">
          <UiButton :disabled="!draft || busy || Boolean(sourceError)" @click="save"><UiIcon name="save" />保存草稿</UiButton>
          <UiButton variant="primary" :disabled="!draft || busy || published || publishUnknown || Boolean(sourceError)" @click="openPublish"><UiIcon name="versions" />发布新版本</UiButton>
        </div>
      </header>
      <p v-if="conflict" class="side-banner" role="alert">{{ conflict }}
        <UiButton variant="text" :disabled="busy" @click="perform(async () => { await sync(true); })">以我的修改为准</UiButton>
        <UiButton variant="text" :disabled="busy" @click="discard">采用 Agent 的版本</UiButton></p>
      <p v-if="error" class="form-error pad" role="alert">{{ error }}</p>
      <p v-if="publishUnknown" class="side-banner">发布结果未知，请刷新版本列表核对后再发布。<UiButton variant="text" @click="emit('refreshReleases')">刷新版本列表</UiButton></p>
      <p v-if="!draft" class="hint pad">在对话中描述目标，编排 Agent 会生成流程草稿；也可以载入已发布版本或已保存的草稿。</p>
      <StageTimeline v-else :design="design" />
      <details class="foot source">
        <summary>查看或编辑草稿 JSON</summary>
        <textarea :value="source" aria-label="直接编辑草稿 JSON" rows="14" spellcheck="false" :disabled="busy" @input="edit(($event.target as HTMLTextAreaElement).value)"></textarea>
        <p class="form-error" role="alert">{{ sourceError }}</p>
      </details>
      <div class="side-row">
        <select v-model="pick" aria-label="选择已发布版本" :disabled="busy || !releases.length">
          <option value="">{{ releases.length ? "载入已发布版本作为起点…" : "暂无已发布版本" }}</option>
          <option v-for="release in releases" :key="release" :value="release">{{ release }}</option>
        </select>
        <UiButton :disabled="!pick || busy" @click="loadRelease">载入</UiButton>
      </div>
    </template>
    <p v-else class="hint pad">新建编排会话或打开已保存的草稿后，可以在这里审阅和修改流程。</p>
    <details class="side-list" :open="!sessionId || undefined">
      <summary>已保存的草稿（{{ saved.drafts.value.length }}）</summary>
      <p v-if="!saved.drafts.value.length" class="hint">还没有保存的草稿。</p>
      <ul><li v-for="item in saved.drafts.value" :key="item.id">
        <button type="button" class="link" :disabled="busy" @click="emit('openSaved', item.id)">{{ item.title }}</button>
        <span class="hint">{{ item.stages }} 个阶段 · {{ savedTime(item.savedAt) }}</span>
        <button type="button" class="side-delete" :disabled="busy" :aria-label="'删除草稿 ' + item.title" @click="removeSaved(item.id, item.title)">×</button>
      </li></ul>
    </details>
    <ConfirmDialog ref="publishDialog" :busy="busy" :blocked="publishUnknown || !reviewed" title-id="publish-title" title="发布草稿" note="发布会生成新版本，上一版本仍会保留。"
      close-label="关闭发布确认" error-id="publish-error" :error="publishError" action-id="confirm-publish" action-label="发布新版本" @confirm="publish">
      <dl class="publish-rows"><div v-for="[label, text] in reviewed?.rows" :key="label"><dt>{{ label }}</dt><dd>{{ text }}</dd></div></dl>
    </ConfirmDialog>
  </section>
</template>

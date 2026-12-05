<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref, watch } from "vue";
import type { Design } from "../../design-draft.ts";
import { centerLinks, editFlowLink, taskLink } from "../../web-routes.ts";
import UiIcon from "../components/ui-icon.vue";
import PageCrumb from "../components/page-crumb.vue";
import AppBar from "../components/app-bar.vue";
import { useStudio } from "../studio";
import { projectApi } from "../host";
import CenterLink from "../components/center-link.vue";
import UiButton from "../components/ui-button.vue";
import { runners, validDraft } from "../features/design-draft.ts";
import { useCenterHost } from "../host.ts";
import { readCenter } from "../services/center-client.ts";
import "../styles/directory.css";

const host = useCenterHost(), lifetime = new AbortController();
onScopeDispose(() => lifetime.abort());
const releases = ref<string[]>([]), page = ref(1), loading = ref(true), error = ref("");
const designs = ref(new Map<string, Design>()), errors = ref(new Map<string, string>());
const pageCount = computed(() => Math.ceil(releases.value.length / 8));
const visible = computed(() => releases.value.slice((page.value - 1) * 8, page.value * 8));
const message = (e: unknown) => e instanceof Error ? e.message : String(e);
async function loadDesign(release: string, signal: AbortSignal) {
  errors.value.delete(release);
  try {
    const data = await readCenter(host, "/api/designer/load", { release }, signal);
    if (!validDraft(data.draft)) throw new Error("版本草稿格式无效");
    if (!signal.aborted) designs.value.set(release, data.draft);
  } catch (e) { if (!signal.aborted) errors.value.set(release, message(e)); }
}
watch(visible, (items, _, onCleanup) => {
  const abort = new AbortController();
  onCleanup(() => abort.abort());
  for (const release of items) if (!designs.value.has(release)) void loadDesign(release, abort.signal);
});
const studio = useStudio();
async function startBrief() {
  try { await studio.startBrief(); } catch (cause) { error.value = message(cause); }
}
async function refresh() {
  loading.value = true; error.value = "";
  try {
    const data = await readCenter(host, "/api/designer/info", {}, lifetime.signal);
    if (!Array.isArray(data.releases) || !data.releases.every((v): v is string => typeof v === "string")) throw new Error("版本列表无效");
    releases.value = data.releases;
    page.value = Math.min(page.value, Math.max(pageCount.value, 1));
  } catch (e) { error.value = message(e); }
  finally { loading.value = false; }
}
onMounted(refresh);
</script>

<template>
  <AppBar />
  <main class="shell directory"><PageCrumb label="流程" />
    <header class="page-head"><div><h1>流程库</h1><p v-if="!loading && !error" class="meta"><UiIcon name="library" />已发布 {{ releases.length }} 个版本</p></div><UiButton variant="text" :disabled="loading" @click="refresh">刷新</UiButton></header>
    <section v-if="!loading && !releases.includes('document-brief-v1')" class="starter-card"><div class="feature-mark"><UiIcon name="layers"/></div><div><h2>资料整理</h2><p>由 Codex 将输入材料整理为可下载的文档。</p></div><UiButton variant="primary" @click="startBrief">使用流程</UiButton></section>
    <section class="panel"><div class="panel-head"><div class="panel-title"><UiIcon name="versions" /><h2>已发布流程</h2></div></div>
    <p v-if="error" role="alert">{{ error }}</p><p v-else-if="loading" role="status">正在读取已发布版本…</p>
    <div v-else-if="!releases.length" class="empty-state"><UiIcon name="versions" /><h3>还没有已发布的流程</h3>
      <p>在对话里描述目标，编排 Agent 会生成流程草稿，确认后发布到这里。</p><CenterLink class="btn" :href="centerLinks.chat">去对话里设计流程</CenterLink></div>
    <template v-else>
      <ul class="directory-list"><li v-for="release in visible" :key="release" class="flow-card">
        <div class="directory-row"><div>
          <h3>{{ designs.get(release)?.title ?? (errors.has(release) ? "版本读取失败" : "正在读取版本…") }}</h3>
          <code class="directory-meta">{{ release }}</code></div>
          <div v-if="designs.has(release)" class="directory-actions">
            <CenterLink class="btn primary" :href="taskLink(release)"><UiIcon name="play" />使用流程</CenterLink>
            <CenterLink class="btn" :href="editFlowLink(release)"><UiIcon name="edit" />基于此版本修改</CenterLink>
            <a class="btn" :href="projectApi('/api/expert-releases/' + encodeURIComponent(release) + '/workspace.zip',studio.project)" download>导出 Workspace</a>
          </div></div>
        <p v-if="errors.has(release)" role="alert">{{ errors.get(release) }} <UiButton variant="text" @click="loadDesign(release, lifetime.signal)">重试</UiButton></p>
        <details v-if="designs.has(release)"><summary>{{ designs.get(release)?.stages.length }} 个阶段</summary>
          <ol><li v-for="stage in designs.get(release)?.stages" :key="stage.id"><strong>{{ stage.name ?? stage.id }}</strong> · {{ runners.get(stage.runner) }}
            <p v-for="step in stage.steps" :key="step.id">{{ step.instruction }} · 交付 {{ step.output }}</p></li></ol>
        </details>
      </li></ul>
      <nav v-if="pageCount > 1" class="directory-pager" aria-label="流程版本分页">
        <UiButton :disabled="page <= 1" @click="page--">上一页</UiButton><span>{{ page }} / {{ pageCount }}</span><UiButton :disabled="page >= pageCount" @click="page++">下一页</UiButton>
      </nav>
    </template>
  </section></main>
</template>

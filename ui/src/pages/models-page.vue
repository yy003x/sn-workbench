<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref } from "vue";
import AppBar from "../components/app-bar.vue";
import CenterLink from "../components/center-link.vue";
import { modelSettingsLink } from "../../web-routes.ts";
import PageCrumb from "../components/page-crumb.vue";
import UiButton from "../components/ui-button.vue";
import { useCenterHost } from "../host.ts";
import { isObject, readCenter } from "../services/center-client.ts";

interface Model { id: string; active: boolean; locked: boolean }
function isModel(row: unknown): row is Model {
  return isObject(row) && typeof row.id === "string" && typeof row.locked === "boolean"
    && typeof row.active === "boolean";
}
const host = useCenterHost(), lifetime = new AbortController();
onScopeDispose(() => lifetime.abort());
const models = ref<Model[]>([]), readOnly = ref(false), loaded = ref(false), busy = ref(false);
const query = ref(""), error = ref(""), notice = ref("");
const visible = computed(() => models.value.filter(row => row.id.toLowerCase().includes(query.value.trim().toLowerCase())));
async function request(body: Record<string, string> = {}, success = "") {
  if (busy.value) return;
  busy.value = true; error.value = ""; notice.value = "";
  try {
    const data = await readCenter(host, "/api/designer/models", body, lifetime.signal);
    if (!Array.isArray(data.models) || !data.models.every(isModel) || typeof data.readOnly !== "boolean") throw new Error("模型列表格式无效");
    models.value = data.models;
    readOnly.value = data.readOnly;
    loaded.value = true;
    if (success) { query.value = ""; notice.value = success; }
  } catch (e) {
    if (!lifetime.signal.aborted) error.value = e instanceof Error ? e.message : String(e);
  } finally { busy.value = false; }
}
function remove(row: Model) {
  const detail = row.active ? "删除后需重新选择工作台模型。" : "";
  if (host.confirm("删除模型 " + row.id + "？" + detail)) void request({ action: "delete", id: row.id }, "已删除模型");
}
onMounted(() => request());
</script>

<template>
  <AppBar :busy="busy" />
  <main id="models-page" class="shell">
    <PageCrumb label="模型" />
    <header class="page-head">
      <div><h1>模型列表</h1><p v-if="loaded" class="meta">已配置 {{ models.length }} 个模型</p></div>
      <CenterLink class="btn primary" :disabled="!loaded || readOnly || busy" :href="modelSettingsLink()">新增模型</CenterLink>
    </header>
    <section class="panel" aria-label="已配置的模型" :aria-busy="busy">
      <div class="toolbar">
        <label class="field"><input v-model="query" type="search" placeholder="搜索模型 ID" aria-label="搜索模型 ID" spellcheck="false"></label>
        <UiButton variant="text" :disabled="busy" @click="request()">刷新</UiButton>
      </div>
      <p v-if="error" role="alert" class="feedback form-error">{{ error }}</p>
      <p v-if="notice || readOnly" class="feedback" role="status">{{ notice || "模型列表由环境变量提供，只能查看。" }}</p>
      <table aria-label="模型列表">
        <thead><tr><th scope="col">模型 ID</th><th scope="col">状态</th><th scope="col">操作</th></tr></thead>
        <tbody><tr v-for="row in visible" :key="row.id">
          <th scope="row"><code>{{ row.id }}</code></th>
          <td><span :class="row.active ? 'tag green' : 'muted'">{{ row.active ? '使用中' : '候选' }}</span></td>
          <td><div class="actions"><CenterLink class="settings-link" :aria-label="'编辑 ' + row.id" :disabled="busy" :href="modelSettingsLink(row.id)">编辑</CenterLink>
            <UiButton variant="text" :aria-label="'删除 ' + row.id" :disabled="row.locked || busy" @click="remove(row)">删除</UiButton></div></td>
        </tr></tbody>
      </table>
      <p v-if="!visible.length && (loaded || busy)" class="empty">{{ !loaded ? '正在读取模型…' : models.length ? '没有匹配的模型' : '尚未配置模型' }}</p>
    </section>
  </main>
</template>

<style scoped>
.toolbar { padding: 16px 22px; display: flex; align-items: center; gap: 10px; justify-content: space-between; }
.toolbar .field { margin: 0; width: min(100%, 360px); min-width: 0; }
table { width: 100%; border-collapse: collapse; table-layout: fixed; }
th, td { text-align: left; padding: 17px 22px; border-top: 1px solid var(--line); overflow-wrap: anywhere; }
thead th { background: var(--soft); color: var(--muted); font-size: 12px; padding-block: 9px; }
th:first-child { width: 44%; }
th:last-child { width: 148px; }
code { font: 500 14px var(--mono); }
.feedback, .empty { padding: 12px 22px; }
.muted, .empty { color: var(--muted); }
@media (max-width: 760px) {
  .toolbar, th, td { padding-inline: 12px; }
  th:first-child { width: 40%; }
  th:last-child { width: 75px; }
  .actions { gap: 0; }
}
</style>

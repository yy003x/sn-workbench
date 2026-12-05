<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref, watch } from "vue";
import { taskLink } from "../../web-routes.ts";
import UiIcon from "../components/ui-icon.vue";
import PageCrumb from "../components/page-crumb.vue";
import AppBar from "../components/app-bar.vue";
import CenterLink from "../components/center-link.vue";
import FormField from "../components/form-field.vue";
import UiButton from "../components/ui-button.vue";
import { statusText, statusTone, taskStatuses } from "../features/task-status.ts";
import { useCenterHost } from "../host.ts";
import { isObject, readCenter } from "../services/center-client.ts";
import "../styles/directory.css";

const host = useCenterHost();
const lifetime = new AbortController();
onScopeDispose(() => lifetime.abort());
const services = ref<{ name: string; running: boolean; error?: string }[]>([]);
const status = ref("");
const workspace = ref(host.currentUrl().searchParams.get("workspace") ?? ""), page = ref(1), revision = ref(0);
type TaskRow = { id: string; status: string; updated: string };
const tasks = ref<TaskRow[]>([]);
const total = ref(0), pages = ref(0), loading = ref(false), initializing = ref(true);
const serviceError = ref(""), error = ref(""), warning = ref(""), progress = ref("");
const selected = computed(() => services.value.find(s => s.name === workspace.value));
async function loadServices() {
  initializing.value = true;
  serviceError.value = "";
  try {
    const data = await readCenter(host, "/api/services", {}, lifetime.signal);
    if (!Array.isArray(data.services)) throw new Error("Workspace 列表无效");
    services.value = data.services.map(s => {
      if (!isObject(s) || typeof s.name !== "string" || typeof s.running !== "boolean") throw new Error("Workspace 信息无效");
      return { name: s.name, running: s.running, error: typeof s.error === "string" ? s.error : undefined };
    });
    if (!selected.value) workspace.value = (services.value.find(s => s.running) ?? services.value[0])?.name ?? "";
    revision.value++;
  } catch (e) { serviceError.value = e instanceof Error ? e.message : String(e); }
  finally { initializing.value = false; }
}
function taskPage(data: Record<string, unknown>) {
  if (!Array.isArray(data.tasks) || typeof data.total !== "number" || !Number.isSafeInteger(data.totalPages) || typeof data.totalPages !== "number" || data.totalPages < 0) throw new Error("任务列表格式无效");
  const rows = data.tasks.map(t => {
    if (!isObject(t) || typeof t.taskId !== "string" || typeof t.status !== "string") throw new Error("任务摘要格式无效");
    return { id: t.taskId, status: t.observation === "unavailable" ? "unavailable" : t.status, updated: typeof t.updatedAt === "string" ? t.updatedAt : "" };
  });
  return { rows, total: data.total, pages: data.totalPages };
}
let capability: { workspace: string; revision: number; supported: boolean; warning: string } | undefined;
let previous: { workspace: string; filter: string; revision: number; queryId?: string; rows?: TaskRow[] } | undefined;
watch([workspace, page, status, revision], async ([name, n, filter, version], _, onCleanup) => {
  const abort = new AbortController();
  onCleanup(() => abort.abort());
  tasks.value = []; total.value = 0; pages.value = 0; error.value = ""; warning.value = ""; progress.value = "";
  if (previous?.workspace !== name || previous.filter !== filter || previous.revision !== version) previous = undefined;
  loading.value = Boolean(name && selected.value?.running);
  if (!loading.value) return;
  const path = "/api/workspaces/" + encodeURIComponent(name);
  const list = (body: Record<string, unknown>) => readCenter(host, path + "/list", body, abort.signal);
  try {
    if (filter && (capability?.workspace !== name || capability.revision !== version)) {
      try {
        const help = await readCenter(host, path + "/help", {}, abort.signal);
        if (abort.signal.aborted) return;
        capability = { workspace: name, revision: version, supported: isObject(help.capabilities) && help.capabilities.taskListFilterQuery === true, warning: "" };
      } catch (cause) {
        if (abort.signal.aborted) return;
        capability = { workspace: name, revision: version, supported: false, warning: "筛选能力查询失败，已改用分页列表核对。" + (cause instanceof Error ? cause.message : String(cause)) };
      }
    }
    warning.value = filter ? capability?.warning ?? "" : "";
    let result;
    if (filter && !capability?.supported) {
      let rows = previous?.rows;
      if (!rows) {
        const matches = new Map<string, TaskRow>();
        let last = 1;
        for (let i = 1; i <= last; i++) {
          const part = taskPage(await list({ page: i, pageSize: 100 }));
          if (abort.signal.aborted) return;
          if (i === 1) last = part.pages;
          for (const task of part.rows) {
            if (task.status === filter) matches.set(task.id, task);
            else matches.delete(task.id);
          }
        }
        rows = [...matches.values()];
        previous = { workspace: name, filter, revision: version, rows };
      }
      result = { rows: rows.slice((n - 1) * 20, n * 20), total: rows.length, pages: Math.ceil(rows.length / 20) };
    } else {
      let queryId = previous?.queryId, scanned = 0;
      for (;;) {
        const data = await list({ page: n, pageSize: 20, ...(filter ? { statusFilter: filter, queryId } : {}) });
        if (abort.signal.aborted) return;
        if (filter) {
          if (typeof data.queryId !== "string" || (queryId && queryId !== data.queryId) || typeof data.complete !== "boolean") throw new Error("筛选查询回执无效");
          queryId = data.queryId;
          previous = { workspace: name, filter, revision: version, queryId };
          if (!data.complete) {
            if (typeof data.scanned !== "number" || data.scanned <= scanned || typeof data.taskCount !== "number" || data.scanned >= data.taskCount) throw new Error("筛选进度无效");
            scanned = data.scanned; progress.value = `已核对 ${scanned} / ${data.taskCount} 个任务…`;
            continue;
          }
        }
        result = taskPage(data); break;
      }
    }
    tasks.value = result.rows; total.value = result.total; pages.value = result.pages;
    page.value = Math.min(page.value, Math.max(1, pages.value));
  } catch (e) { if (!abort.signal.aborted) error.value = e instanceof Error ? e.message : String(e); }
  finally { if (!abort.signal.aborted) loading.value = false; }
});
onMounted(loadServices);
</script>

<template>
  <AppBar />
  <main class="shell directory"><PageCrumb label="任务" />
    <header class="page-head"><div><h1>任务</h1><p v-if="workspace" class="meta"><UiIcon name="server" />{{ workspace }}</p></div>
      <CenterLink v-if="selected?.running" class="btn primary" :href="taskLink(workspace)"><UiIcon name="play" />新任务</CenterLink>
    </header>
    <section class="panel"><div class="panel-head"><div class="panel-title"><UiIcon name="tasklist" /><h2>任务列表</h2></div><UiButton variant="text" :disabled="initializing || loading" @click="loadServices">刷新</UiButton></div>
    <div class="filters"><FormField label="Workspace"><select v-model="workspace" @change="page = 1"><option v-for="s in services" :key="s.name" :value="s.name">{{ s.name }}{{ s.error ? "（状态未知）" : s.running ? "" : "（未运行）" }}</option></select></FormField>
    <FormField label="状态"><select v-model="status" @change="page = 1"><option value="">全部状态</option><option v-for="key in taskStatuses" :key="key" :value="key">{{ statusText(key) }}</option></select></FormField></div>
    <p v-if="warning" role="status">{{ warning }}</p>
    <p v-if="serviceError || error" role="alert">{{ serviceError || error }}</p>
    <p v-else-if="initializing || loading" role="status">{{ progress || "正在读取列表…" }}</p>
    <p v-else-if="!selected">还没有 Workspace。</p>
    <p v-else-if="selected.error" role="alert">读取 Workspace 状态失败。{{ selected.error }}</p>
    <p v-else-if="!selected.running">这个 Workspace 服务尚未运行，暂时无法查询。</p>
    <template v-else>
      <p v-if="!tasks.length">{{ status ? "没有符合该状态的任务。" : "这个 Workspace 下还没有任务。" }}</p>
      <template v-else>
        <p class="directory-meta">共 {{ total }} 个任务</p>
        <div class="list-head" aria-hidden="true"><span>Task ID</span><span>Workspace</span><span>状态</span><span>更新时间</span><span>操作</span></div>
        <ul class="directory-list"><li class="list-row" v-for="task in tasks" :key="task.id">
          <CenterLink class="task-id link" :href="taskLink(workspace, task.id)">{{ task.id }}</CenterLink>
          <span class="task-flow">{{ workspace }}</span><span class="task-state tag" :class="statusTone(task.status)">{{ statusText(task.status) }}</span>
          <time>{{ task.updated || "—" }}</time><CenterLink class="btn resume" :href="taskLink(workspace, task.id)"><UiIcon name="comment-discussion" />继续对话</CenterLink>
        </li></ul>
        <nav v-if="pages > 1" class="directory-pager" aria-label="任务分页">
          <UiButton :disabled="page <= 1" @click="page--">上一页</UiButton><span>{{ page }} / {{ pages }}</span>
          <UiButton :disabled="page >= pages" @click="page++">下一页</UiButton>
        </nav>
      </template>
    </template>
  </section></main>
</template>

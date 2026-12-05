<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import AppBar from "../components/app-bar.vue";
import CenterLink from "../components/center-link.vue";
import PageCrumb from "../components/page-crumb.vue";
import SettingsPanel from "./settings-panel.vue";
import { useModelSettings, type ModelEditor } from "../features/model-settings.ts";
import { centerPages, centerView } from "../../web-routes.ts";
import { useCenterHost } from "../host.ts";
import { readCenter } from "../services/center-client.ts";
import "../styles/workspace.css";

// 设置页：工作台外观与共享 LLM 连接。Key 只进不出，离开页面或保存成功后清空输入。
const host = useCenterHost(), lifetime = new AbortController();
const params = host.currentUrl().searchParams, id = params.get("model");
const editor: ModelEditor | null = id !== null ? { kind: "edit", id } : params.get("newModel") === "1" ? { kind: "create" } : null;
const settings = useModelSettings(editor);
const loaded = ref(false);
const error = ref(""), toastText = ref("");
let toastTimer: ReturnType<typeof setTimeout> | undefined;
onBeforeUnmount(() => { lifetime.abort(); clearTimeout(toastTimer); settings.form.apiKey = ""; });
function toast(note: string) {
  toastText.value = note;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastText.value = ""; }, 2600);
}
function applyLlm(data: Record<string, unknown>) {
  const value = <T,>(key: string, fallback: T) => (data[key] ?? fallback) as T;
  Object.assign(settings.connection, {
    envFile: value("envFile", ""), error: value("error", null), baseUrl: value("baseUrl", null), endpoint: value("endpoint", null), keyConfigured: data.keyConfigured === true,
    protocol: value("protocol", "openai-chat"), protocolPaths: value("protocolPaths", {}), customEndpoint: data.customEndpoint === true, maxOutputTokens: value("maxOutputTokens", null),
    modelCandidates: value("modelCandidates", []), model: value("model", null), sources: value("sources", {}), keyReference: value("keyReference", null),
  });
}
function fill() {
  settings.reset();
  error.value = id !== null && !settings.connection.modelCandidates.includes(id) ? "要编辑的模型已变更，请返回列表重新选择。" : "";
  if (editor?.kind === "create" && settings.connection.sources.modelCandidates === "env") error.value = "模型列表由环境变量提供，只能查看。";
}
function close() {
  settings.form.apiKey = "";
  const url = host.currentUrl();
  const from = new URL(editor ? centerPages.models : host.previousPage() || centerPages.chat, url);
  const target = from.origin === url.origin && centerView(from.pathname) && from.pathname !== centerPages.settings ? from.pathname + from.search + from.hash : centerPages.chat;
  host.navigate(target, "replace");
}
async function submit() {
  if (settings.busy || !loaded.value) return;
  settings.busy = true; error.value = "";
  try {
    const update = settings.changes();
    if (!Object.keys(update).length) { toast("设置没有变化"); return; }
    const editingUrl = host.currentUrl().href;
    applyLlm(await readCenter(host, "/api/designer/settings", update, lifetime.signal));
    if (host.currentUrl().href !== editingUrl) return;
    if (editor) { close(); return; }
    fill();
    toast("设置已保存，立即生效");
  } catch (cause) { if (!lifetime.signal.aborted) error.value = cause instanceof Error ? cause.message : String(cause); }
  finally { settings.busy = false; }
}
onMounted(async () => {
  settings.busy = true;
  try {
    const data = await readCenter(host, "/api/designer/info", {}, lifetime.signal);
    applyLlm(data);
    settings.skills = Array.isArray(data.skills) ? data.skills.filter((name): name is string => typeof name === "string") : [];
    fill();
    loaded.value = true;
  } catch (cause) { if (!lifetime.signal.aborted) error.value = "模型信息读取失败：" + (cause instanceof Error ? cause.message : String(cause)); }
  finally { settings.busy = false; }
});
</script>

<template>
  <AppBar :busy="settings.busy" />
  <main class="shell directory">
    <PageCrumb :label="editor ? '模型' : '设置'" />
    <nav v-if="!editor" class="settings-links" aria-label="其他设置">
      <CenterLink class="btn" href="/models">模型列表</CenterLink>
      <CenterLink class="btn" href="/sinan?tab=settings">Runtime 设置</CenterLink>
      <CenterLink class="btn" href="/console">服务控制台</CenterLink>
    </nav>
    <SettingsPanel :model="settings" :error="error" :loaded="loaded" @submit="submit" @close="close" />
    <div class="toast" :class="{ show: toastText }" role="status" aria-live="polite">{{ toastText }}</div>
  </main>
</template>

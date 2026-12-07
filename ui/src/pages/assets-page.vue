<script setup lang="ts">
import { computed, onBeforeUnmount, onMounted, ref, watch } from "vue";
import AppBar from "../components/app-bar.vue";
import PageCrumb from "../components/page-crumb.vue";
import UiIcon from "../components/ui-icon.vue";
import UiButton from "../components/ui-button.vue";
import CenterLink from "../components/center-link.vue";
import { useCenterHost } from "../host";
import { readCenter } from "../services/center-client";
import { assetLabels, sizeLabel, useStudio, type Asset, type AssetGroup, type AssetPage, type Preview } from "../studio";
import { taskLink } from "../../web-routes";

const host = useCenterHost(), studio = useStudio();
const group = ref<AssetGroup | "">("");
const search = ref(""), query = ref(""), page = ref(1), refresh = ref(0);
const result = ref<AssetPage | null>(null), selected = ref<Asset | null>(null), preview = ref<Preview | null>(null);
const previewTitle = computed(() => {
  const asset = selected.value;
  if (!asset) return "";
  return asset.title || (asset.group === "deliveries" && preview.value?.name) || asset.name;
});
function openAsset(filter: AssetGroup | "", asset?: Pick<Asset, "group" | "ref">) {
  const params = new URLSearchParams();
  if (filter) params.set("group", filter);
  if (asset) {
    params.set("ref", asset.ref);
    if (asset.group !== filter) params.set("fileGroup", asset.group);
  }
  host.openPage("/assets?" + params);
}
function knownGroup(value: string | null): value is AssetGroup {
  return value !== null && Object.hasOwn(assetLabels, value);
}
watch(() => host.currentUrl().search, () => {
  const params = host.currentUrl().searchParams;
  const filter = params.get("group");
  group.value = knownGroup(filter) ? filter : "";
  const key = params.get("ref"), kind = params.get("fileGroup") || group.value;
  selected.value = key && knownGroup(kind)
    ? result.value?.items.find(item => item.ref === key && item.group === kind)
        ?? {group: kind, ref: key, name: key.split("/").pop() || key, updated: ""}
    : null;
}, { immediate: true });
const loading = ref(false), error = ref(""), previewError = ref(""), copied = ref(false), opening = ref(false);
const pageCount = computed(() => Math.max(1,Math.ceil((result.value?.total || 0)/30)));
const icon = (g: AssetGroup) => g === "skills" ? "layers" : g === "knowledge" ? "library" : g === "deliveries" ? "tasklist" : "file";
const date = (iso: string) => new Date(iso).toLocaleDateString("zh-CN", {month:"short",day:"numeric"});
watch(search, (value, _, cleanup) => { const timer = setTimeout(() => { query.value = value.trim(); }, 180); cleanup(() => clearTimeout(timer)); });
watch(group, () => { page.value=1; });
watch(query, () => { page.value=1; if (selected.value) openAsset(group.value); });
watch([group,query,page,refresh], async (_, __, cleanup) => {
  const abort = new AbortController(); cleanup(() => abort.abort()); loading.value=true; error.value="";
  try {
    const data = await readCenter(host,"/api/studio/assets",{group:group.value,search:query.value,page:page.value},abort.signal);
    if (!abort.signal.aborted) result.value = data as unknown as AssetPage;
  } catch(cause) { if (!abort.signal.aborted) { result.value=null; error.value=String(cause); } }
  finally { if (!abort.signal.aborted) loading.value=false; }
},{immediate:true});
watch(selected, async (asset, _, cleanup) => {
  preview.value=null; previewError.value=""; copied.value=false;
  if (!asset) return;
  const abort=new AbortController(); cleanup(()=>abort.abort());
  try {
    const data=await readCenter(host,"/api/studio/preview",{group:asset.group,ref:asset.ref},abort.signal);
    if (!abort.signal.aborted) preview.value=data as unknown as Preview;
  } catch(cause) { if (!abort.signal.aborted) previewError.value=String(cause); }
},{immediate:true});
const canReuse=computed(()=>Boolean(preview.value?.text?.trim()) && !preview.value?.truncated && (preview.value?.text?.length ?? 0)<14500);
async function useFile(){
  if (!selected.value || opening.value) return;
  opening.value=true;
  try { await studio.startBrief(selected.value); } catch(cause) { previewError.value=String(cause); }
  finally { opening.value=false; }
}
async function copy() {
  try { await navigator.clipboard.writeText(preview.value?.text || ""); copied.value=true; }
  catch { previewError.value="浏览器未允许复制，可以选中正文复制。"; }
}
function escape(e: KeyboardEvent) { if(e.key==="Escape" && selected.value) openAsset(group.value); }
onMounted(()=>window.addEventListener("keydown",escape)); onBeforeUnmount(()=>window.removeEventListener("keydown",escape));
</script>
<template>
  <AppBar/><main class="shell directory asset-page"><PageCrumb label="资产"/>
  <header class="page-head"><div><h1>项目资产</h1><p class="meta">{{ studio.name.value }}的知识、技能、资料和交付文件</p></div>
    <UiButton variant="text" :disabled="loading" @click="refresh++">刷新</UiButton></header>
  <div class="asset-layout" :class="{ 'with-preview': selected }">
    <section class="panel catalog-panel" aria-label="项目文件">
      <div class="catalog-tools"><div class="catalog-tabs" aria-label="资产类别"><button :aria-pressed="group===''" @click="openAsset('')">全部</button>
        <button v-for="(label,key) in assetLabels" :key="key" :aria-pressed="group===key" @click="openAsset(key)">{{ label }}<small v-if="result">{{result.counts[key]}}</small></button>
      </div><input v-model="search" class="search-field" aria-label="搜索项目资产" type="search" placeholder="搜索文件名或路径"></div>
      <p v-if="error" class="form-error pad" role="alert">{{error}}</p>
      <p v-else-if="loading" class="empty-state" role="status">正在读取项目资产…</p>
      <p v-else-if="!result?.items.length" class="empty-state">{{ query ? '没有匹配的文件。' : '当前类别还没有文件。' }}</p>
      <ul v-else class="asset-list"><li v-for="item in result.items" :key="item.group+item.ref">
        <button :aria-pressed="selected?.ref===item.ref && selected?.group===item.group" @click="openAsset(group,item)">
          <span class="asset-symbol" :data-group="item.group"><UiIcon :name="icon(item.group)"/></span>
          <span class="asset-identity"><strong>{{item.title || item.name}}</strong>
            <small v-if="item.group==='deliveries' && item.taskId">{{item.taskId}}</small>
            <small v-else-if="item.ref !== (item.title || item.name)">{{item.ref}}</small>
          </span>
          <span class="asset-type">{{assetLabels[item.group]}}</span><time>{{date(item.updated)}}</time><UiIcon name="chevron-right"/>
        </button></li></ul>
      <div v-if="result && !loading" class="catalog-foot"><span>共 {{result.total}} 项</span><div v-if="pageCount>1"><button :disabled="page<=1" @click="page--">上一页</button> {{page}} / {{pageCount}} <button :disabled="page>=pageCount" @click="page++">下一页</button></div></div>
    </section>
    <aside v-if="selected" class="panel asset-preview" aria-label="文件预览"><div class="preview-head"><span>{{assetLabels[selected.group]}}</span><button aria-label="关闭预览" @click="openAsset(group)">×</button></div>
      <h2>{{previewTitle}}</h2><small>{{ sizeLabel(preview?.bytes ?? selected.bytes) }}</small><p v-if="selected.ref !== previewTitle" class="asset-path">{{selected.ref}}</p>
      <p v-if="previewError" role="alert" class="form-error">{{previewError}}</p><p v-else-if="!preview" role="status">正在读取…</p>
      <template v-if="preview"><pre v-if="preview.text!==null" class="file-content">{{preview.text}}</pre><p v-else class="hint">此文件格式无法在浏览器里预览文本。</p>
      <p v-if="preview.truncated" class="hint">当前预览文件的前 64 KiB。</p>
      <div class="preview-actions"><UiButton v-if="canReuse" variant="primary" :disabled="opening" @click="useFile">用于资料整理</UiButton>
      <UiButton v-if="preview.text" @click="copy">{{copied?'已复制':'复制预览'}}</UiButton>
      <a class="btn" :href="preview.url" download>下载文件</a>
      <CenterLink v-if="preview.workspace && preview.taskId" class="btn" :href="taskLink(preview.workspace, preview.taskId, preview.sessionId)">查看来源任务</CenterLink></div></template>
    </aside>
  </div></main>
</template>

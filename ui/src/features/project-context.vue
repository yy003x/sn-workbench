<script setup lang="ts">
import { onMounted, onScopeDispose, ref } from "vue";
import { useStudio, assetLabels, type AssetPage } from "../studio";
import { useCenterHost } from "../host";
import { readCenter } from "../services/center-client";
import CenterLink from "../components/center-link.vue";
import UiIcon from "../components/ui-icon.vue";
const studio=useStudio(), host=useCenterHost(), abort=new AbortController();
const inventory=ref<AssetPage|null>(null), error=ref("");
onMounted(async()=>{try { inventory.value=await readCenter(host,"/api/studio/assets",{},abort.signal) as unknown as AssetPage; }
  catch(cause){if(!abort.signal.aborted) error.value=String(cause);}});
onScopeDispose(()=>abort.abort());
const groups=["knowledge","skills","documents","outputs","deliveries"] as const;
const assetLink = (group: string, ref: string) => "/assets?" + new URLSearchParams({ group, ref });
</script>
<template><section class="project-context"><div class="context-heading"><span class="needle" aria-hidden="true"></span><div><small>当前项目</small><h3>{{studio.name.value}}</h3></div></div>
  <p v-if="error" class="form-error" role="alert">{{error}}</p>
  <div v-else class="resource-rows"><CenterLink v-for="g in groups" :key="g" :href="'/assets?group='+g">
    <UiIcon :name="g==='knowledge'?'library':g==='skills'?'layers':g==='deliveries'?'tasklist':'file'"/>
    <span>{{assetLabels[g]}}</span><b>{{inventory?.counts[g] ?? '…'}}</b><UiIcon name="chevron-right"/></CenterLink></div>
  <div v-if="inventory?.items.length" class="context-recent"><h4>最近更新</h4>
    <CenterLink v-for="item in inventory.items.slice(0,3)" :key="item.group+item.ref" :href="assetLink(item.group,item.ref)" :title="item.title || item.name"><UiIcon name="file"/><span>{{item.title || item.name}}</span></CenterLink>
  </div><CenterLink href="/assets" class="context-all">查看全部资产</CenterLink></section></template>

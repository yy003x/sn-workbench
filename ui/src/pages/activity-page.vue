<script setup lang="ts">
import { computed, onMounted, onScopeDispose, ref } from "vue";
import AppBar from "../components/app-bar.vue";
import PageCrumb from "../components/page-crumb.vue";
import UiButton from "../components/ui-button.vue";
import UiIcon from "../components/ui-icon.vue";
import CenterLink from "../components/center-link.vue";
import { useStudio } from "../studio";
import { useCenterHost } from "../host";
import { readCenter } from "../services/center-client";
import { statusText, statusTone } from "../features/task-status";
import { taskLink } from "../../web-routes";
import type { RunList } from "../types";
import { api } from "../api";
type Row={id:string; source:"expert"|"runtime"; title:string; state:string; updated:string; owner:string; href:string};
type ExpertRow={taskId:string; sessionId?:string; workspace:string; expert:string; taskInput:unknown; status:string; updatedAt:string};
const host=useCenterHost(), studio=useStudio(), scope=host.currentUrl().searchParams.get("workspace") || "";
const source=ref<""|"expert"|"runtime">(""), search=ref(""), state=ref("");
const expertRows=ref<Row[]>([]),runtimeRows=ref<Row[]>([]), expertError=ref(""),runtimeError=ref("");
const expertNext=ref<number|null>(null),runtimeNext=ref<string|null>(null), expertBusy=ref(false),runtimeBusy=ref(false);
const lifetime=new AbortController(); onScopeDispose(()=>lifetime.abort());
const stateNames:Record<string,string>={queued:"排队中",completed:"已完成",cancelled:"已停止",paused:"已暂停",requires_action:"待处理",needs_reconciliation:"待核对"};
const display=(s:string)=>stateNames[s] || statusText(s);
const rows=computed(()=>[...expertRows.value,...runtimeRows.value].filter(r=>(!source.value||r.source===source.value) &&
  (!state.value||display(r.state)===state.value) && (r.id+" "+r.title+" "+r.owner).toLocaleLowerCase().includes(search.value.toLocaleLowerCase())).sort((a,b)=>b.updated.localeCompare(a.updated)));
const states=computed(()=>[...new Set([...expertRows.value,...runtimeRows.value].map(r=>display(r.state)))]);
const date=(s:string)=>s?new Date(s).toLocaleString("zh-CN",{month:"2-digit",day:"2-digit",hour:"2-digit",minute:"2-digit"}):"—";
async function experts(more=false){
  if(expertBusy.value)return;
  expertBusy.value=true;expertError.value="";
  try{
    const result=await readCenter(host,"/api/studio/tasks",{offset:more?expertNext.value:0,workspace:scope},lifetime.signal);
    const batch=(result.items as ExpertRow[]).map((t):Row=>({id:t.taskId,title:typeof t.taskInput==="string"?t.taskInput:t.expert,
      source:"expert",owner:t.expert,state:t.status,updated:t.updatedAt,href:taskLink(t.workspace,t.taskId,t.sessionId)}));
    expertRows.value=more?[...expertRows.value,...batch.filter(r=>!expertRows.value.some(e=>e.id===r.id&&e.href===r.href))]:batch;
    expertNext.value=typeof result.next==="number"?result.next:null;
  } catch(cause){if(!lifetime.signal.aborted)expertError.value=String(cause);} finally {expertBusy.value=false;}
}
async function runs(more=false){
  if(runtimeBusy.value)return;
  runtimeBusy.value=true;runtimeError.value="";
  try{
    const query=new URLSearchParams({project:studio.project,limit:"30",before_run_id:more?runtimeNext.value || "":""});
    const data=await api<RunList>("/api/runtime/runs?"+query,{signal:lifetime.signal});
    const batch=data.runs.map((r):Row=>({id:r.run_id,title:r.run_id,source:"runtime",owner:r.profile_id || "Runtime",
      state:r.state || "unknown",updated:r.updated_at || r.created_at || "",href:"/sinan?"+new URLSearchParams({tab:"runs",run:r.run_id})}));
    runtimeRows.value=more?[...runtimeRows.value,...batch.filter(r=>!runtimeRows.value.some(e=>e.id===r.id))]:batch;
    runtimeNext.value=data.next_cursor || null;
  }catch(cause){if(!lifetime.signal.aborted)runtimeError.value=cause instanceof Error?cause.message:String(cause);}finally{runtimeBusy.value=false;}
}
function reload(){void experts();if(!scope)void runs();}
onMounted(reload);
</script>
<template><AppBar/><main class="shell directory activity-page"><PageCrumb label="任务"/>
  <header class="page-head"><div><h1>任务</h1><p class="meta">{{studio.name.value}}的专家任务与 Runtime 执行记录</p></div>
    <div class="actions"><CenterLink href="/tasks/session" class="btn primary">新建 ACP 任务</CenterLink><UiButton @click="reload" :disabled="expertBusy || runtimeBusy">刷新</UiButton></div></header>
  <section class="panel catalog-panel"><div class="catalog-tools"><div class="catalog-tabs" aria-label="任务来源">
    <button :aria-pressed="source===''" @click="source=''">全部</button><button :aria-pressed="source==='expert'" @click="source='expert'">专家任务</button>
    <button v-if="!scope" :aria-pressed="source==='runtime'" @click="source='runtime'">Runtime 执行</button>
    </div><div class="activity-filters"><select aria-label="任务状态" v-model="state"><option value="">全部状态</option><option v-for="s in states" :key="s">{{s}}</option></select>
    <input v-model="search" type="search" class="search-field" aria-label="查找任务" placeholder="搜索任务、专家或 ID"></div></div>
    <div v-if="runtimeError && source!=='expert'" class="inline-notice"><UiIcon name="terminal"/><div><strong>Runtime 记录暂不可用</strong><small>{{runtimeError}}</small></div><button @click="runs()" :disabled="runtimeBusy">重试</button></div>
    <p v-if="expertError && source!=='runtime'" role="alert" class="form-error pad">{{expertError}}</p>
    <ul v-if="rows.length" class="asset-list"><li v-for="r in rows" :key="r.href"><CenterLink :href="r.href"><span class="asset-symbol" :data-group="r.source==='expert'?'skills':'knowledge'"><UiIcon :name="r.source==='expert'?'tasklist':'terminal'"/></span>
      <span class="asset-identity"><strong>{{r.title}}</strong><small>{{r.source==='expert'?'专家任务':'Runtime 执行'}} · {{r.owner}}</small></span>
      <span class="tag" :class="statusTone(r.state)">{{display(r.state)}}</span><time>{{date(r.updated)}}</time><UiIcon name="chevron-right"/></CenterLink></li></ul>
    <div v-else class="empty-state"><UiIcon name="tasklist"/><h3>{{expertBusy || runtimeBusy?'正在读取任务…':search || state?'没有匹配的任务':'暂无可展示的任务'}}</h3>
      <CenterLink v-if="!expertBusy && !runtimeBusy && !search && !state && source!=='runtime'" class="btn" href="/flows">从流程启动任务</CenterLink></div>
    <div class="catalog-foot"><CenterLink :href="'/tasks/workspace'+(scope?'?workspace='+encodeURIComponent(scope):'')">按专家查看与控制 <UiIcon name="chevron-right"/></CenterLink>
      <button v-if="expertNext!==null && source!=='runtime'" :disabled="expertBusy" @click="experts(true)">更多专家任务</button>
      <button v-if="runtimeNext && source!=='expert'" :disabled="runtimeBusy" @click="runs(true)">更多 Runtime 记录</button></div>
  </section></main></template>

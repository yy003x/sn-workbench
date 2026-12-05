<script setup lang="ts">
import { onBeforeUnmount, onMounted, ref } from "vue";
import { createElement } from "react";
import { createRoot, type Root } from "react-dom/client";
import { App } from "../App";
import legacyCss from "../styles.css?inline";
import runtimeTheme from "../styles/runtime.css?inline";
import AppBar from "../components/app-bar.vue";
import PageCrumb from "../components/page-crumb.vue";
import CenterLink from "../components/center-link.vue";
import { useStudio } from "../studio";
import { useCenterHost } from "../host";
const studio=useStudio(), host=useCenterHost(), panel=ref<HTMLElement|null>(null);
const params=host.currentUrl().searchParams, directory=params.get("scope")==="directory";
let root: Root | undefined;
onMounted(()=>{
  const shadow=panel.value!.attachShadow({mode:"open"});
  const style=document.createElement("style");
  // 旧界面的基础排版只作用在 Runtime 视图内，并继承同一个外观选择。
  style.textContent = legacyCss + "\n" + runtimeTheme;
  const mount=document.createElement("div"); shadow.append(style,mount);
  root=createRoot(mount); root.render(createElement(App,{project:directory ? undefined : studio.project,
    initialTab:params.get("tab") || undefined, runId:params.get("run") || undefined}));
});
onBeforeUnmount(()=>root?.unmount());
</script>
<template><AppBar/><main class="shell runtime-page"><PageCrumb label="Runtime 工作区"/>
  <header class="page-head"><div><h1>Runtime 工作区</h1><p class="meta">由本机 sn-cli 提供会话、运行记录和诊断。</p></div>
    <CenterLink class="btn" :href="directory?'/sinan':'/sinan?scope=directory'">{{directory?'返回项目':'打开独立目录'}}</CenterLink></header>
  <div ref="panel" class="panel runtime-surface"></div></main></template>

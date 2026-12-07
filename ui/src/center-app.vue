<script setup lang="ts">
import { computed, defineAsyncComponent, provide, watchEffect } from "vue";
import { appearanceKey, createAppearance } from "./features/appearance.ts";
import { centerPages, centerView } from "../web-routes.ts";
import { useCenterHost } from "./host.ts";
import { createStudio, studioKey } from "./studio";
import "./styles/studio.css";
const host = useCenterHost();
const studio = createStudio(host);
provide(studioKey, studio);
provide(appearanceKey, createAppearance());
const pages = {
  publication: defineAsyncComponent(() => import("./pages/published-page.vue")),
  console: defineAsyncComponent(() => import("./pages/console-page.vue")),
  chat: defineAsyncComponent(() => import("./pages/chat-page.vue")),
  settings: defineAsyncComponent(() => import("./pages/settings-page.vue")),
  tasks: defineAsyncComponent(() => import("./pages/activity-page.vue")),
  taskSession: defineAsyncComponent(() => import("./pages/acp-task-page.vue")),
  workspaceTasks: defineAsyncComponent(() => import("./pages/tasks-page.vue")),
  flows: defineAsyncComponent(() => import("./pages/flows-page.vue")),
  models: defineAsyncComponent(() => import("./pages/models-page.vue")),
  assets: defineAsyncComponent(() => import("./pages/assets-page.vue")),
  runtime: defineAsyncComponent(() => import("./pages/runtime-page.vue")),
};
watchEffect(() => {
  const url = host.currentUrl();
  if (url.pathname === centerPages.settings && url.hash === "#models") host.navigate(centerPages.models, "replace");
});
const view = computed(() => centerView(host.currentUrl().pathname));
const titles = { console: "控制台", chat: "对话", settings: "设置", tasks: "任务", taskSession: "任务会话", workspaceTasks:"专家任务", flows: "流程", models: "模型列表", publication: "已发布文件", assets: "资产", runtime: "Runtime 工作区" };
watchEffect(() => { document.title = (view.value ? titles[view.value] + " · " : "") + studio.name.value + " · 司南工作台"; });
</script>

<template>
  <KeepAlive include="ChatPage"><component v-if="view" :is="pages[view]" :key="view === 'settings' || view === 'runtime' ? view + host.currentUrl().search : view" /></KeepAlive>
</template>

<script setup lang="ts">
import { computed, nextTick, onBeforeUnmount, onMounted, ref } from "vue";
import { activeNavigation, centerLinks, centerPages, mainNavigation } from "../../web-routes.ts";
import { useCenterHost } from "../host.ts";
import { useAppearance } from "../features/appearance.ts";
import { useStudio } from "../studio";
import CenterLink from "./center-link.vue";
import UiIcon from "./ui-icon.vue";
import "../styles/sidebar.css";
defineProps<{ busy?: boolean }>();
const host = useCenterHost();
const appearance = useAppearance();
const studio = useStudio();
const open = ref(false);
const mobileQuery = window.matchMedia("(max-width: 959px)");
const mobile = ref(mobileQuery.matches);
const menuButton = ref<HTMLButtonElement>();
const closeButton = ref<HTMLButtonElement>();

// 侧栏把“工作台”与“运行时”分开：日常入口在上，诊断与配置在下。
const secondaryNavigation = [
  { label: "模型", href: centerLinks.models, key: "models", icon: "layers" },
  { label: "设置", href: centerLinks.settings, key: "settings", icon: "gear" },
] as const;
const runtimeNavigation = [
  { label: "Runtime 工作区", href: centerLinks.runtime, key: "runtime", icon: "terminal" },
  { label: "服务控制台", href: centerLinks.console, key: "console", icon: "layout" },
] as const;
const current = computed(() => {
  const path = host.currentUrl().pathname;
  if (path === centerPages.settings) return "settings";
  if (path === centerPages.console) return "console";
  if (path === centerPages.runtime) return "runtime";
  if (path === "/published") return "assets";
  return activeNavigation(host.currentUrl());
});
const currentTitle = computed(() =>
  [...mainNavigation, ...secondaryNavigation, ...runtimeNavigation].find(item => item.key === current.value)?.label ?? "司南工作台");
const themes = [
  { id: "light", label: "浅色" },
  { id: "dark", label: "深色" },
  { id: "system", label: "跟随" },
] as const;
async function show() {
  open.value = true;
  await nextTick();
  if (open.value) closeButton.value?.focus();
}
function close() {
  if (!open.value) return;
  if (mobile.value) menuButton.value?.focus();
  open.value = false;
}
function resize() {
  mobile.value = mobileQuery.matches;
  if (!mobile.value) close();
  else if (document.activeElement?.closest("#app-sidebar")) menuButton.value?.focus();
}
function onKey(event: KeyboardEvent) { if (event.key === "Escape") close(); }
let stopNavigation: (() => void) | undefined;
onMounted(() => {
  window.addEventListener("keydown", onKey);
  mobileQuery.addEventListener("change", resize);
  stopNavigation = host.onNavigate(close);
});
onBeforeUnmount(() => {
  window.removeEventListener("keydown", onKey);
  mobileQuery.removeEventListener("change", resize);
  stopNavigation?.();
});
</script>

<template>
  <!-- 窄屏：吸顶工具条负责打开侧栏。宽屏下隐藏，侧栏常驻。 -->
  <header class="mobile-bar">
    <button ref="menuButton" type="button" class="mobile-menu" aria-label="打开导航" aria-controls="app-sidebar" :aria-expanded="open" @click="show"><UiIcon name="menu" /></button>
    <CenterLink class="mobile-brand" :href="centerLinks.home" :disabled="busy" aria-label="司南工作台首页">
      <img class="brand-mark" src="/favicon.svg" width="26" height="26" alt=""><strong>司南</strong>
    </CenterLink>
    <span class="mobile-title">{{ currentTitle }}</span>
    <button type="button" class="mobile-theme" :aria-label="appearance.resolved.value === 'dark' ? '切换到浅色主题' : '切换到深色主题'"
      :aria-pressed="appearance.resolved.value === 'dark'" @click="appearance.select(appearance.resolved.value === 'dark' ? 'light' : 'dark')">
      <UiIcon name="color-mode" /></button>
  </header>

  <div v-if="open" class="sidebar-backdrop" aria-hidden="true" @click="close"></div>

  <aside id="app-sidebar" class="app-sidebar" :class="{ open }" :inert="mobile && !open"
    :aria-hidden="mobile && !open ? 'true' : undefined" aria-label="主导航">
    <div class="sidebar-brand">
      <CenterLink :href="centerLinks.home" :disabled="busy" aria-label="司南工作台首页" @click="close">
        <span class="brand-tile"><img class="brand-mark" src="/favicon.svg" width="30" height="30" alt=""></span>
        <span class="brand-copy"><strong>司南</strong><small>SINAN WORKBENCH</small></span>
      </CenterLink>
      <button ref="closeButton" type="button" class="sidebar-close" aria-label="关闭导航" @click="close"><UiIcon name="close" /></button>
    </div>

    <CenterLink class="workspace-card" :href="centerLinks.assets" :disabled="busy" @click="close">
      <span class="needle" aria-hidden="true"></span>
      <span class="workspace-copy"><small>当前工作区</small><strong>{{ studio.name.value }}</strong></span>
      <UiIcon name="chevron-right" />
    </CenterLink>

    <nav class="sidebar-nav" aria-label="主菜单">
      <p class="nav-label">工作台</p>
      <CenterLink v-for="item in mainNavigation" :key="item.key" class="nav-item" :href="item.href" :disabled="busy"
        :aria-current="current === item.key ? 'page' : undefined" @click="close">
        <UiIcon :name="item.icon" /><span>{{ item.label }}</span>
      </CenterLink>

      <p class="nav-label">配置</p>
      <CenterLink v-for="item in secondaryNavigation" :key="item.key" class="nav-item" :href="item.href" :disabled="busy"
        :aria-current="current === item.key ? 'page' : undefined" @click="close">
        <UiIcon :name="item.icon" /><span>{{ item.label }}</span>
      </CenterLink>

      <p class="nav-label">运行时</p>
      <CenterLink v-for="item in runtimeNavigation" :key="item.key" class="nav-item" :href="item.href" :disabled="busy"
        :aria-current="current === item.key ? 'page' : undefined" @click="close">
        <UiIcon :name="item.icon" /><span>{{ item.label }}</span>
      </CenterLink>
    </nav>

    <div class="sidebar-foot">
      <div class="theme-switch" role="group" aria-label="外观主题">
        <button v-for="theme in themes" :key="theme.id" type="button" :aria-pressed="appearance.mode.value === theme.id"
          @click="appearance.select(theme.id)">{{ theme.label }}</button>
      </div>
    </div>
  </aside>

  <p v-if="studio.error.value" class="studio-alert" role="alert">{{ studio.error.value }}</p>
</template>

<script setup lang="ts">
import { activeNavigation, centerLinks, mainNavigation } from "../../web-routes.ts";
import { useCenterHost } from "../host.ts";
import { useAppearance } from "../features/appearance.ts";
import { useStudio } from "../studio";
import CenterLink from "./center-link.vue";
import UiIcon from "./ui-icon.vue";
defineProps<{ busy?: boolean }>();
const host = useCenterHost();
const appearance = useAppearance();
const studio = useStudio();
</script>

<template>
  <header class="top appbar studio-bar"><div class="top-in">
    <CenterLink class="brand" :href="centerLinks.home" :disabled="busy" aria-label="司南工作台首页">
      <img class="brand-mark" src="/favicon.svg" width="32" height="32" alt=""><strong class="brand-name">司南工作台</strong>
    </CenterLink>
    <!-- 当前项目始终可见：铜色指针只用于标记“当前位置”。 -->
    <label class="studio-project" :title="'当前项目：' + studio.name.value"><span class="needle" aria-hidden="true"></span>
      <span class="studio-project-label" aria-hidden="true">项目</span><span class="sr-only">当前项目</span>
      <select :value="studio.project" :disabled="busy || !studio.choices.value.length" @change="studio.change(($event.target as HTMLSelectElement).value)">
        <option v-if="!studio.choices.value.some(p => p.id === studio.project)" :value="studio.project">{{ studio.name.value }}</option>
        <option v-for="p in studio.choices.value" :key="p.id" :value="p.id">{{ p.title }}</option>
      </select><svg class="studio-project-chevron" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4 6l4 4 4-4" stroke="currentColor" stroke-width="1.5" stroke-linecap="round" stroke-linejoin="round"/></svg>
    </label>
    <nav class="nav main-navigation" aria-label="主导航">
      <CenterLink v-for="item in mainNavigation" :key="item.key" :href="item.href" :disabled="busy"
        :aria-current="activeNavigation(host.currentUrl()) === item.key ? 'page' : undefined">
        <UiIcon :name="item.icon" /><span>{{ item.label }}</span>
      </CenterLink>
    </nav>
    <div class="tools">
      <button type="button" class="utility" aria-label="切换明暗主题" :aria-pressed="appearance.resolved.value === 'dark'"
        :title="appearance.resolved.value === 'dark' ? '切换到浅色主题' : '切换到深色主题'"
        @click="appearance.select(appearance.resolved.value === 'dark' ? 'light' : 'dark')"><UiIcon name="color-mode" /></button>
      <slot name="settings"><CenterLink class="utility" aria-label="设置" title="设置" :href="centerLinks.settings"><UiIcon name="gear" /></CenterLink></slot>
    </div>
  </div></header>
  <p v-if="studio.error.value" class="studio-alert" role="alert">{{ studio.error.value }}</p>
</template>

<script setup lang="ts">
import { centerLinks } from "../../web-routes.ts";
import CenterLink from "./center-link.vue";
import UiIcon from "./ui-icon.vue";
defineProps<{ label: string }>();
</script>

<template>
  <nav class="crumb" aria-label="位置"><CenterLink :href="centerLinks.home"><UiIcon name="layout" />工作台</CenterLink><UiIcon name="chevron-right" /><span aria-current="page">{{ label }}</span></nav>
</template>

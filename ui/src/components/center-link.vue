<script setup lang="ts">
import { initialProject, projectLink, useCenterHost } from "../host.ts";
const props = defineProps<{ href: string; disabled?: boolean }>();
const host = useCenterHost();
function follow(event: MouseEvent) {
  if (props.disabled) { event.preventDefault(); return; }
  if (event.button || event.metaKey || event.ctrlKey || event.shiftKey || event.altKey) return;
  event.preventDefault();
  host.openPage(props.href);
}
</script>
<template>
  <a :href="projectLink(href, initialProject(host.currentUrl()))" :aria-disabled="disabled || undefined" @click="follow"><slot /></a>
</template>

<script setup lang="ts">
import CenterLink from "./center-link.vue";
defineProps<{ items: { label: string; href: string }[]; busy?: boolean; title: string }>();
</script>
<template>
  <details v-if="items.length" class="recent-links">
    <summary>{{ title }}</summary>
    <ul><li v-for="item in items" :key="item.href"><CenterLink :href="item.href" :disabled="busy">{{ item.label }}</CenterLink></li></ul>
  </details>
</template>
<style>
.recent-links { margin-bottom: 12px; color: var(--muted); font-size: 12.5px; }
.recent-links summary { cursor: pointer; }
.recent-links ul { list-style: none; margin: 6px 0; padding: 0; }
.recent-links a { display: inline-block; padding: 4px 0; color: var(--teal); overflow-wrap: anywhere; }
</style>

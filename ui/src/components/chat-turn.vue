<script setup lang="ts">
import UiIcon from "./ui-icon.vue";
defineProps<{ author: string; user?: boolean; time?: string; content: string }>();
</script>

<template>
  <article class="turn" :class="{ 'user-turn': user }">
    <div class="who"><UiIcon v-if="!user" name="layers" /><span class="name">{{ author }}</span><time v-if="time">{{ time }}</time></div>
    <p>{{ content }}</p><slot />
  </article>
</template>

<style>
.turn { margin-bottom: 24px; }
.who { display: flex; align-items: center; gap: 8px; margin-bottom: 6px; color: var(--sub); font-size: 12.5px; font-weight: 600; }
.who .icon { color: var(--teal); font-size: 15px; }
.who time { font-weight: 400; color: var(--muted); font-size: 12px; }
/* 正文用阅读字号与行高；用户消息收在浅底气泡里，Agent 回复直接排在纸面上。 */
.turn > p { color: var(--ink); font-size: var(--read-size); line-height: var(--read-leading); white-space: pre-wrap; }
.user-turn .who { justify-content: flex-end; }
.user-turn > p { width: fit-content; max-width: 88%; margin-left: auto; padding: 10px 14px; background: var(--soft); border: 1px solid var(--line); border-radius: 12px 4px 12px 12px; }
</style>

<script setup lang="ts">
withDefaults(defineProps<{
  variant?: "primary" | "quiet" | "send" | "text";
  type?: "button" | "submit" | "reset";
}>(), { variant: "quiet", type: "button" });
</script>

<template>
  <button :type="type" :class="variant === 'text' ? 'settings-link' : ['btn', variant]"><slot /></button>
</template>

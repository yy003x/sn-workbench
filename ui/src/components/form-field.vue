<script setup lang="ts">
defineProps<{ label: string }>();
</script>

<template>
  <label class="field"><span>{{ label }}<slot name="note" /></span><slot /></label>
</template>

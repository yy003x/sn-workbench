<script setup lang="ts">
import UiButton from "./ui-button.vue";
import { useTemplateRef } from "vue";
defineProps<{
  titleId: string; title: string; note?: string; errorId: string; error?: string;
  actionId: string; actionLabel: string; closeLabel: string; busy?: boolean; blocked?: boolean;
}>();
const emit = defineEmits<{ confirm: []; close: [] }>();
const dialog = useTemplateRef("dialog");
const open = () => dialog.value?.showModal();
const close = () => dialog.value?.close();
defineExpose({ open, close });
</script>

<template>
  <dialog ref="dialog" class="panel" :aria-labelledby="titleId" @cancel="busy && $event.preventDefault()" @close="emit('close')">
    <div class="panel-head">
      <div><h2 :id="titleId">{{ title }}</h2><p v-if="note" class="sub">{{ note }}</p></div>
      <button type="button" class="close" data-close :disabled="busy" :aria-label="closeLabel" @click="close">×</button>
    </div>
    <slot />
    <p class="form-error" :id="errorId" role="alert">{{ error }}</p>
    <div class="panel-actions">
      <UiButton data-close :disabled="busy" @click="close">取消</UiButton>
      <UiButton variant="primary" :id="actionId" :disabled="busy || blocked" @click="emit('confirm')">{{ actionLabel }}</UiButton>
    </div>
  </dialog>
</template>

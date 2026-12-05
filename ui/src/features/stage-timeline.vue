<script setup lang="ts">
import UiIcon from "../components/ui-icon.vue";
import { computed } from "vue";
import { runners, type DesignDraft } from "./design-draft.ts";
const props = defineProps<{ design: DesignDraft }>();
const rows = computed(() => (props.design.state.draft?.stages ?? []).map((stage, index, stages) => {
  const change = props.design.changes.value.find(item => item.id === stage.id);
  return { stage, index, change, previousOutput: stages[index - 1]?.steps.at(-1)?.output,
    open: props.design.state.stageExpansion.get(stage.id) ?? Boolean(change) };
}));
</script>

<template>
  <ol class="stages" id="stages">
    <li v-for="{ stage, index, change, previousOutput, open } in rows" :key="stage.id" class="stage" :class="{ 'is-changed': change, changed: change }" :data-id="stage.id">
      <span class="num">{{ String(index + 1).padStart(2, "0") }}</span>
      <div class="stage-content">
        <button class="stage-summary stage-toggle" :aria-controls="'stage-detail-' + stage.id" :aria-expanded="open" @click="design.state.stageExpansion.set(stage.id, !open)">
          <strong class="stage-name">{{ stage.name ?? stage.id }}</strong><span class="runner" title="执行器">{{ runners.get(stage.runner) }}</span>
          <span v-if="change" class="tag mark green">本次修改</span>
          <svg class="chevron" viewBox="0 0 16 16" fill="none" aria-hidden="true"><path d="M4 6l4 4 4-4" stroke="currentColor" stroke-width="1.4" stroke-linecap="round" stroke-linejoin="round"/></svg>
        </button>
        <p class="brief stage-desc">{{ stage.steps[0].instruction }}{{ stage.steps.length > 1 ? "（共 " + stage.steps.length + " 步）" : "" }}</p>
        <div class="detail stage-data" :id="'stage-detail-' + stage.id" :hidden="!open">
          <div v-if="change" class="ledger diff">
            <template v-for="field in change.fields" :key="field.label">
              <div class="ledger-head diff-head"><UiIcon name="git-compare" />{{ field.label }}变更</div>
              <div class="ledger-diff tokens">
                <div v-if="field.before !== undefined" class="side"><small>改前</small> <del><code class="token old">{{ field.before }}</code></del></div>
                <span v-if="field.before !== undefined && field.after !== undefined" class="arrow">→</span>
                <div v-if="field.after !== undefined" class="side"><small>改后</small> <strong><code class="token new">{{ field.after }}</code></strong></div>
                <span v-if="field.description" class="token">{{ field.description }}</span>
              </div>
            </template>
          </div>
          <dl class="facts">
            <div><dt>输入</dt><dd v-if="index">本次任务输入；上游交付物：<code>{{ previousOutput }}</code></dd><dd v-else>本次任务提交的输入</dd></div>
            <template v-for="step in stage.steps" :key="step.id">
              <div><dt>执行步骤</dt><dd><span class="step-id">{{ step.id }}</span><span v-if="stage.steps.length > 1">{{ step.instruction }}</span></dd></div>
              <div><dt>交付物</dt><dd><span class="file"><UiIcon name="file" />{{ step.output }}</span></dd></div>
            </template>
          </dl>
        </div>
      </div>
    </li>
  </ol>
</template>

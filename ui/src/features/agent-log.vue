<script setup lang="ts">
import { computed, nextTick, reactive, ref, watch } from "vue";
import ChatTurn from "../components/chat-turn.vue";
import UiButton from "../components/ui-button.vue";
import UiIcon from "../components/ui-icon.vue";
import type { AgentItem, AgentSessionState } from "./agent-session.ts";

// 会话记录：用户与 Agent 的消息、工具调用（含确认）、需要人决定的问题和草稿更新。
const props = defineProps<{ agent: AgentSessionState; empty: string }>();
const emit = defineEmits<{ show: [panel: "draft" | "task"] }>();
const notes = reactive<Record<string, string>>({});
const log = ref<HTMLElement | null>(null);
const statusLabels: Record<string, [string, string]> = {
  pending: ["待执行", ""], waiting: ["待确认", "draft"], running: ["执行中", "blue"], done: ["完成", "green"],
  error: ["失败", "red"], denied: ["已拒绝", ""], unknown: ["结果未知", "red"], answered: ["已回答", "green"], cancelled: ["已取消", ""],
};
const visible = computed(() => props.agent.items.value.filter(item => item.kind !== "assistant" || item.text));
const pending = computed(() => props.agent.session.value?.pendingCallId ?? null);
const busy = computed(() => props.agent.busy.value);
const time = (iso: string) => new Date(iso).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
const json = (value: unknown) => typeof value === "string" ? value : JSON.stringify(value, null, 2);
const alwaysRule = (item: AgentItem) => item.target ? `${item.name}(${item.target.replace(/\*/g, "")})` : String(item.name);
const artifactLabels: Record<string, string> = { draft: "流程草稿" };
watch(() => visible.value.length, async () => { await nextTick(); log.value?.scrollTo({ top: log.value.scrollHeight }); });

function decide(item: AgentItem, decision: "allow" | "always" | "deny") {
  void props.agent.permit(item.id, decision, notes[item.id]?.trim() || undefined);
}
function reply(item: AgentItem, answer: string) {
  if (answer.trim()) void props.agent.answer(item.id, answer.trim());
}
</script>

<template>
  <div ref="log" class="agent-log" aria-live="polite">
    <slot v-if="!visible.length" name="empty"><p class="hint">{{ empty }}</p></slot>
    <template v-for="item in visible" :key="item.id">
      <ChatTurn v-if="item.kind === 'user'" author="你" user :time="time(item.at)" :content="String(item.text)" />
      <ChatTurn v-else-if="item.kind === 'assistant'" author="Agent" :time="time(item.at)" :content="String(item.text)" />
      <p v-else-if="item.kind === 'notice'" class="agent-notice" :class="{ error: item.level === 'error' }">{{ item.text }}</p>
      <p v-else-if="item.kind === 'artifact'" class="agent-notice agent-artifact">
        <UiIcon name="git-compare" />{{ item.by === "user" ? "你" : "Agent " }}更新了{{ artifactLabels[String(item.name)] ?? item.name }}（第 {{ item.revision }} 版）<template v-if="item.summary">：{{ item.summary }}</template>
        <button v-if="item.name === 'draft'" type="button" class="link" @click="emit('show', 'draft')">查看</button>
      </p>

      <article v-else-if="item.kind === 'decision'" class="agent-card" :class="{ active: pending === item.id }">
        <header><UiIcon name="comment-discussion" /><strong>需要你决定</strong><span class="tag" :class="statusLabels[String(item.status)]?.[1]">{{ statusLabels[String(item.status)]?.[0] }}</span></header>
        <p class="agent-pre">{{ item.question }}</p>
        <p v-if="item.answer" class="agent-answer">回答：{{ item.answer }}</p>
        <template v-if="pending === item.id">
          <div v-if="item.options?.length" class="actions"><UiButton v-for="option in item.options" :key="option" :disabled="busy" @click="reply(item, option)">{{ option }}</UiButton></div>
          <form class="agent-inline" @submit.prevent="reply(item, notes[item.id] ?? ''); notes[item.id] = ''">
            <input v-model="notes[item.id]" placeholder="或输入你的回答" maxlength="16000"><UiButton type="submit" variant="send" :disabled="busy">回答</UiButton>
          </form>
        </template>
      </article>

      <details v-else-if="item.kind === 'tool'" class="agent-tool" :class="{ active: pending === item.id }" :open="pending === item.id || undefined">
        <summary>
          <UiIcon :name="item.readOnly ? 'file' : 'play'" /><code>{{ item.name }}</code><span v-if="item.target" class="agent-target">{{ item.target }}</span>
          <span class="tag" :class="statusLabels[String(item.status)]?.[1]">{{ statusLabels[String(item.status)]?.[0] ?? item.status }}</span>
          <span v-if="item.progress && item.status === 'running'" class="agent-progress">{{ item.progress }}</span>
        </summary>
        <div class="agent-tool-body">
          <p v-if="item.summary" class="agent-pre">{{ item.summary }}</p>
          <p v-if="item.note" class="agent-notice">{{ item.note }}</p>
          <div v-if="pending === item.id" class="agent-permit">
            <p><strong>需要确认这次{{ item.readOnly ? "读取" : "写操作" }}</strong></p>
            <input v-model="notes[item.id]" placeholder="可选：给 Agent 的说明（拒绝时会一并告诉它）" maxlength="2000">
            <div class="actions">
              <UiButton variant="primary" :disabled="busy" @click="decide(item, 'allow')">允许一次</UiButton>
              <UiButton :disabled="busy" :title="'保存 allow 规则：' + alwaysRule(item) + '。deny 和 ask 规则优先。'" @click="decide(item, 'always')">允许并保存规则 {{ alwaysRule(item) }}</UiButton>
              <UiButton :disabled="busy" @click="decide(item, 'deny')">拒绝</UiButton>
            </div>
          </div>
          <h4>参数</h4><pre>{{ json(item.args) }}</pre>
          <template v-if="item.result"><h4>结果</h4><pre>{{ item.result }}</pre></template>
        </div>
      </details>
    </template>
  </div>
</template>

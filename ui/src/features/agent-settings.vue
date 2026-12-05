<script setup lang="ts">
import { reactive, watch } from "vue";
import UiButton from "../components/ui-button.vue";
import FormField from "../components/form-field.vue";
import { modeLabels, type AgentSessionState, type PermissionMode } from "./agent-session.ts";

// 所有 Agent 共用的权限与读取范围；规则写入中心的 Agent 设置文件。
const props = defineProps<{ agent: AgentSessionState }>();
const emit = defineEmits<{ close: [] }>();
const form = reactive({ mode: "ask" as PermissionMode, allow: "", ask: "", deny: "", readRoots: "" });
const lines = (value: string) => value.split("\n").map(line => line.trim()).filter(Boolean);
function reset() {
  const settings = props.agent.info.value?.settings;
  if (!settings) return;
  Object.assign(form, { mode: settings.permissions.mode, allow: settings.permissions.allow.join("\n"), ask: settings.permissions.ask.join("\n"),
    deny: settings.permissions.deny.join("\n"), readRoots: settings.readRoots.join("\n") });
}
watch(props.agent.info, reset, { immediate: true });
async function save() {
  const saved = await props.agent.saveSettings({ permissions: { mode: form.mode, allow: lines(form.allow), ask: lines(form.ask), deny: lines(form.deny) }, readRoots: lines(form.readRoots) });
  if (saved) emit("close");
}
</script>

<template>
  <section v-if="agent.info.value" class="panel pad agent-settings" aria-labelledby="agent-settings-title">
    <h2 id="agent-settings-title">权限与读取范围</h2>
    <fieldset class="agent-modes"><legend>默认模式</legend>
      <label v-for="mode in agent.info.value.modes" :key="mode"><input type="radio" name="agent-mode" :value="mode" v-model="form.mode">{{ modeLabels[mode] }}</label>
    </fieldset>
    <p class="field-note">编排与问题解决共用这些设置。只读工具（查询状态、读取证据和文件、读写会话草稿）默认直接执行；写操作（启动、停止、继续、重跑、修复、调用、发布或运行流程、保存笔记）按模式处理。规则优先级 deny &gt; ask &gt; allow，每行一条：<code>工具名</code>、<code>工具名(目标)</code>，工具名可用结尾 <code>*</code>，目标中 <code>*</code> 不跨 <code>/</code>、<code>**</code> 匹配任意，例如 <code>workspace_stop(prod-*)</code>、<code>file_read(/path/to/private/**)</code>。</p>
    <div class="agent-rules">
      <FormField label="allow（直接执行）"><textarea v-model="form.allow" rows="4" spellcheck="false"></textarea></FormField>
      <FormField label="ask（先询问）"><textarea v-model="form.ask" rows="4" spellcheck="false"></textarea></FormField>
      <FormField label="deny（拒绝）"><textarea v-model="form.deny" rows="4" spellcheck="false"></textarea></FormField>
    </div>
    <FormField label="额外读取目录（每行一个绝对路径）"><textarea v-model="form.readRoots" rows="3" spellcheck="false" placeholder="/path/to/projects"></textarea></FormField>
    <p class="field-note">登记的 Workspace 根目录自动可读：{{ agent.info.value.workspaces.filter(item => item.root).map(item => item.name + "：" + item.root).join("；") || "暂无" }}。凭据、Task 控制记录和服务 token 始终拒绝读取；读取到的内容会发送给模型服务。</p>
    <div class="panel-actions"><UiButton variant="primary" :disabled="agent.busy.value" @click="save()">保存</UiButton><UiButton :disabled="agent.busy.value" @click="emit('close')">取消</UiButton></div>
  </section>
</template>

<script setup lang="ts">
import { centerPages } from "../../web-routes.ts";
import CenterLink from "../components/center-link.vue";
import UiIcon from "../components/ui-icon.vue";
import { themes, useAppearance } from "../features/appearance.ts";
import UiButton from "../components/ui-button.vue";
import FormField from "../components/form-field.vue";
import { protocolLabels, type ModelSettings } from "../features/model-settings.ts";
const appearance = useAppearance();
const { model, error, loaded } = defineProps<{ model: ModelSettings; error: string; loaded: boolean }>();
const emit = defineEmits<{ submit: []; close: [] }>();
</script>

<template>
<section class="sheet" aria-labelledby="settings-title">
      <div class="page-head">
        <div><h1 id="settings-title">{{ model.editor?.kind === 'create' ? '新增模型' : model.editor ? '编辑模型' : '设置' }}</h1><p v-if="!model.editor" class="meta">工作台外观与模型连接</p></div>
        <UiButton type="button" variant="text" id="settings-back" @click="emit('close')">返回</UiButton>
      </div>
      <div :class="model.editor ? 'model-settings-form' : 'settings-grid'">
        <section v-if="!model.editor" class="panel"><header class="panel-head"><div class="panel-title"><UiIcon name="color-mode" /><h2>外观</h2></div></header>
          <div class="pad"><h3>主题</h3><div class="seg">
            <button v-for="(label, value) in themes" :key="value" class="btn" type="button" :aria-pressed="appearance.mode.value === value" @click="appearance.select(value)">{{ label }}</button>
          </div><p v-if="appearance.notice.value" role="status">{{ appearance.notice.value }}</p>
          <h3>状态预览</h3><div class="actions"><span class="tag draft">草稿未发布</span><span class="tag blue">执行中</span><span class="tag green">已完成</span><span class="tag red">失败</span></div></div>
        </section>
        <section class="panel"><header class="panel-head"><div class="panel-title"><UiIcon name="server" /><h2>模型连接</h2></div></header>
      <form id="settings-form" class="pad" autocomplete="off" @submit.prevent="emit('submit')">
        <div v-if="!model.editor" class="role-settings"><h2 class="settings-title">工作台模型</h2><CenterLink class="settings-link" :href="centerPages.models">管理模型</CenterLink></div>
        <FormField v-if="!model.editor" label="使用模型"><select id="workbench-model" v-model="model.form.model" :disabled="model.locked('model')">
          <option value="">未设置</option>
          <option v-for="name in model.connection.modelCandidates" :key="name" :value="name">{{ name }}</option>
        </select></FormField>
        <template v-else>
          <FormField label="模型 ID"><input v-model="model.form.modelId" required maxlength="256" spellcheck="false" placeholder="填写服务商提供的模型 ID" :disabled="model.locked('modelCandidates') || (model.editor.kind === 'edit' && model.editor.id === model.connection.model && model.locked('model'))"></FormField>
          <p v-if="model.editor.kind === 'create' && !model.connection.modelCandidates.length && loaded" class="field-note">首个模型保存后将自动设为工作台模型。</p>
          <label v-else-if="model.editor.kind === 'create' || model.editor.id !== model.connection.model"><input v-model="model.form.activate" type="checkbox" :disabled="model.locked('model')"> 设为工作台模型</label>
        </template>
        <p class="field-note">对话页的编排与问题解决 Agent 共用工作台模型，模型需支持工具调用。</p>
        <h2 class="settings-title">共享 LLM 连接</h2>
        <p v-if="model.editor" class="field-note">以下连接设置对所有候选模型生效。</p>
        <p class="form-error" id="llm-error" role="alert">{{ model.connection.error ? "当前配置无效：" + model.connection.error : "" }}</p>
        <FormField label="接口协议"><select id="llm-protocol" v-model="model.form.protocol" :disabled="model.locked('protocol')">
          <option v-for="(label, value) in protocolLabels" :key="value" :value="value">{{ label }}</option>
        </select></FormField>
        <FormField label="请求 URL"><input type="url" id="llm-url" :value="model.requestUrl" @input="model.form.endpoint = ($event.target as HTMLInputElement).value" :disabled="model.locked('baseUrl')" maxlength="1024" spellcheck="false" :placeholder="'https://api.example.com/v1' + (model.connection.protocolPaths[model.form.protocol] ?? '')"></FormField>
        <p class="field-note">直接调用填写的完整 URL。</p>
        <FormField label="API Key 环境变量引用"><template #note><em class="field-state" id="llm-key-state">{{ model.connection.keyReference ? model.connection.keyReference + (model.connection.keyConfigured ? ' 已配置' : ' 未设置') : model.connection.keyConfigured ? '已从进程环境加载' : '未配置' }}</em></template><input type="text" id="llm-key" v-model="model.form.apiKey" :disabled="model.locked('apiKey')" maxlength="256" spellcheck="false" autocomplete="off" placeholder="示例 ${MY_API_KEY}"></FormField>
        <p v-if="model.connection.keyConfigured && model.form.endpoint.trim() && model.form.endpoint.trim() !== model.connection.endpoint && !model.form.apiKey" class="field-note">修改 URL 时请重新填写对应的密钥环境变量引用。</p>
        <FormField label="输出上限（token）"><input type="text" inputmode="numeric" id="llm-max-output" v-model="model.form.maxOutputTokens" :disabled="model.locked('maxOutputTokens')" maxlength="7" spellcheck="false" placeholder="留空使用服务默认值"></FormField>
        <div class="seg token-presets" role="group" aria-label="输出上限常用值">
          <button v-for="size in [8192, 16384, 32768, 65536]" :key="size" class="btn" type="button" :disabled="model.locked('maxOutputTokens')" :aria-pressed="model.form.maxOutputTokens === String(size)" @click="model.form.maxOutputTokens = String(size)">{{ size / 1024 }}K</button>
        </div>
        <p class="field-note" id="llm-max-output-note">{{ model.connection.sources.maxOutputTokens === "env" ? "由进程环境变量 PI_EXPERT_LLM_MAX_OUTPUT_TOKENS 提供，页面不能修改。" : "单次回复的最大输出。留空时 OpenAI 两种协议不传该参数，Anthropic 使用 8192（该协议要求必填）。" }}</p>
        <p class="field-note" id="llm-file-note">{{ model.fileNote }}</p>
        <p class="form-error" id="settings-error" role="alert">{{ error }}</p>
        <div class="panel-actions"><UiButton variant="primary" id="save-settings" :disabled="!loaded || model.busy || (model.editor?.kind === 'create' && model.locked('modelCandidates'))" type="submit">{{ model.editor?.kind === 'create' ? '创建模型' : '保存设置' }}</UiButton><UiButton type="button" variant="quiet" id="settings-cancel" :disabled="model.busy" @click="emit('close')">取消</UiButton></div>
        <template v-if="!model.editor">
        <h2 class="settings-title">执行器</h2>
        <dl class="publish-rows settings-rows">
          <div><dt>可选执行器</dt><dd>Pi、Codex、Claude</dd></div>
          <div><dt>可用 Skill</dt><dd id="skills">{{ model.skills.join("、") || "读取中" }}</dd></div>
        </dl>
        <p class="field-note">执行器运行已发布流程的各个阶段，使用各自的认证和模型配置，不使用上面的 LLM 连接。</p>
        </template>
      </form></section></div>
    </section>
</template>

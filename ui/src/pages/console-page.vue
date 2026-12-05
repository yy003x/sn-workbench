<script setup lang="ts">
import PageCrumb from "../components/page-crumb.vue";
import CenterLink from "../components/center-link.vue";
import UiIcon from "../components/ui-icon.vue";
import { mainNavigation, centerPages } from "../../web-routes.ts";
import AppBar from "../components/app-bar.vue";
import UiButton from "../components/ui-button.vue";
import FormField from "../components/form-field.vue";
import { useConsole } from "../features/use-console.ts";
import { useCenterHost } from "../host.ts";
import "../styles/console.css";
const tasksFor = (workspace: string) => centerPages.tasks + "?" + new URLSearchParams({ workspace });
const { form, operations, selected, setParameters, actions, help, services, serviceActions, tasks, listSummary,
  busy, notice, output, links, run, refresh, manage, resetWorkspace, loadHelp, listTasks, queryTask, execute, publish } = useConsole(useCenterHost());
</script>

<template>
<AppBar />
<main class="shell directory console">
  <PageCrumb label="控制台" />
  <header class="page-head"><div><h1 id="console-title">控制台</h1><p class="meta"><UiIcon name="server" />本地工作台</p></div></header>
  <div class="console-grid">
  <section class="panel"><div class="panel-head"><div class="panel-title"><UiIcon name="layout" /><h2>工作台入口</h2></div></div>
    <div class="pad home-links"><CenterLink v-for="item in mainNavigation" :key="item.key" :href="item.href"><UiIcon :name="item.icon" />{{ item.label }}</CenterLink></div>
  </section>
  <section class="panel pad" aria-labelledby="services-heading">
    <div class="section-heading">
      <h2 id="services-heading">Workspace 服务</h2>
      <UiButton variant="text" id="refresh" :disabled="busy" @click="run(refresh)">刷新服务列表</UiButton>
    </div>
    <p class="note">停止服务后，已启动的 Task 仍独立运行。</p>
    <table>
      <thead><tr><th scope="col">服务名称</th><th scope="col">进程状态</th><th scope="col">管理操作</th></tr></thead>
      <tbody id="services">
        <tr v-for="service in services" :key="service.name"><td><CenterLink class="link" :href="tasksFor(service.name)">{{ service.name }}</CenterLink></td><td>{{ service.status }}</td>
          <td><div class="service-actions"><UiButton v-for="(label, op) in serviceActions" :key="op" variant="text" :disabled="busy"
            @click="run(() => manage(service.name, op))">{{ label }}</UiButton></div></td>
        </tr>
      </tbody>
    </table>
  </section>
  </div>
  <section class="panel pad" aria-labelledby="tasks-heading">
    <h2 id="tasks-heading">任务管理</h2>
    <p class="note">201/202 表示请求已受理。Task 状态为 <code>succeeded</code> 时执行成功。</p>
    <div class="workspace-fields">
      <FormField label="Workspace"><select id="workspace" v-model="form.workspace" :disabled="busy" @change="resetWorkspace"><option value="">请选择服务</option><option v-for="s in services" :key="s.name">{{ s.name }}</option></select></FormField>
      <FormField label="列表页码"><input id="page" type="number" min="1" v-model.number="form.page"></FormField>
    </div>
    <div class="actions">
      <UiButton variant="quiet" id="load-help" :disabled="busy" @click="run(loadHelp)">读取专家帮助</UiButton><UiButton variant="quiet" id="list-tasks" :disabled="busy" @click="run(listTasks)">查询任务列表</UiButton>
    </div>
    <div id="tasks">
      <p v-if="listSummary">{{ listSummary }}</p>
      <UiButton v-for="task in tasks" :key="task.id" variant="text" :disabled="busy" @click="run(() => queryTask('status', task.id))">{{ task.label }}</UiButton>
    </div>
    <FormField label="Task ID"><input id="task-id" v-model="form.taskId" @change="setParameters" autocomplete="off"></FormField>
    <div class="actions">
      <UiButton variant="quiet" id="task-status" :disabled="busy" @click="run(() => queryTask('status'))">任务详情</UiButton><UiButton variant="quiet" id="task-result" :disabled="busy" @click="run(() => queryTask('result'))">公开结果</UiButton>
    </div>
    <div class="operation-fields">
      <FormField label="现有 API 操作"><select id="operation" v-model="form.operation" :disabled="busy" aria-describedby="description" @change="setParameters"><option v-for="op in operations" :key="op.name">{{ op.name }}</option></select></FormField>
      <FormField label="已声明的 action"><select id="action" v-model="form.action" :disabled="busy" @change="form.operation = 'action'; setParameters()"><option value="">{{ actions ? '请选择已声明操作' : '请先读取专家帮助' }}</option><option v-for="name in actions" :key="name">{{ name }}</option></select></FormField>
    </div>
    <p class="note" id="description">{{ selected?.description }}</p>
    <FormField label="请求参数（JSON）"><textarea id="parameters" v-model="form.parameters" rows="8" spellcheck="false"></textarea></FormField>
    <div class="actions"><UiButton variant="primary" id="execute" :disabled="busy" @click="run(execute)">提交选定操作</UiButton></div>
    <details><summary>专家帮助 / API 声明</summary><pre id="help">{{ help }}</pre></details>
  </section>
  <section class="panel pad" aria-labelledby="files-heading">
    <h2 id="files-heading">显式发布本地文件</h2>
    <p class="note">仅允许配置的 <code>publishRoots</code>。发布后生成独立副本，更新需重新发布，旧地址仍可使用。</p>
    <FormField label="本地绝对文件路径"><input id="publish-path" v-model="form.path" autocomplete="off" placeholder="/允许的目录/文档.md"></FormField>
    <div class="actions"><UiButton variant="quiet" id="publish" :disabled="busy" @click="run(publish)">发布副本</UiButton></div><div id="published"><a v-for="link in links" :key="link.label" :href="link.url" target="_blank" rel="noopener noreferrer">{{ link.label }}</a></div>
  </section>
  <section class="panel pad" aria-labelledby="response-heading">
    <h2 id="response-heading">操作结果 / 日志</h2>
    <p class="note" id="notice" role="status" aria-live="polite">{{ notice }}</p><pre id="output">{{ output }}</pre>
  </section>
</main>
</template>

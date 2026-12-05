<script setup lang="ts">
import { computed, nextTick, onActivated, onBeforeUnmount, onDeactivated, onMounted, ref, useTemplateRef, watch } from "vue";
import AppBar from "../components/app-bar.vue";
import CenterLink from "../components/center-link.vue";
import UiButton from "../components/ui-button.vue";
import UiIcon from "../components/ui-icon.vue";
import AgentLog from "../features/agent-log.vue";
import AgentSettings from "../features/agent-settings.vue";
import DraftPanel from "../features/draft-panel.vue";
import TaskPanel from "../features/task-panel.vue";
import ProjectContext from "../features/project-context.vue";
import { useStudio } from "../studio";
import { useAgent, type ProfileId } from "../features/agent-session.ts";
import { useSavedDrafts } from "../features/saved-drafts.ts";
import { useRecentTasks } from "../features/recent-tasks.ts";
import { centerLinks, centerPages, centerView } from "../../web-routes.ts";
import { useCenterHost } from "../host.ts";
import { isObject, readCenter } from "../services/center-client.ts";
import "../styles/directory.css";
import "../styles/workspace.css";
import "../styles/agent.css";

// 统一对话页：设计对话、控制对话与编排 Agent 合并为一个对话框。同一个 Agent 引擎按会话的类型（编排 / 问题解决）
// 提供不同工具；右侧面板展示会话的流程草稿和所选 Workspace 的任务。
defineOptions({ name: "ChatPage" });
const host = useCenterHost(), lifetime = new AbortController();
const studio=useStudio(), historyOpen=ref(false), historySearch=ref(""), starterBusy=ref(false);
const message = ref("");
const agent = useAgent(host, (id, sent) => {
  if (agent.session.value?.id === id && message.value === sent) message.value = "";
});
const saved = useSavedDrafts(host, lifetime.signal);
const recent = useRecentTasks(host);
const { sessions, session, info, error, busy } = agent;
const visibleSessions=computed(()=>sessions.value.filter(item=>item.title.toLocaleLowerCase().includes(historySearch.value.toLocaleLowerCase())));
const showSettings = ref(false), toastText = ref("");
const sending = ref(false);
const pane = ref<"chat" | "side">("chat"), side = ref<"project" | "draft" | "task">("project");
const localProfile = ref<ProfileId>("orchestrator"), localWorkspace = ref<string | null>(null), taskId = ref<string | null>(null);
const releases = ref<string[]>([]), services = ref<Array<{ name: string; running: boolean }>>([]);
const expertNames=ref<Record<string,string>>({});
const draftPanel = useTemplateRef<InstanceType<typeof DraftPanel>>("draftPanel");
const taskPanel = useTemplateRef<InstanceType<typeof TaskPanel>>("taskPanel");
const profileLabels: Record<ProfileId, string> = { orchestrator: "编排", solver: "问题解决" };
const placeholders: Record<ProfileId, string> = {
  orchestrator: "描述想完成的事，例如“设计一个两阶段的 PRD 评审流程，先提取需求再检查验收标准，确认后运行”。编排 Agent 会生成流程草稿、启动并观测任务，需要你决定时会停下来问你。",
  solver: "提问、查询或排查，例如“最新失败的那个任务为什么失败？给出处理建议”。问题解决 Agent 会查询任务与证据文件，按权限停止、继续或重跑任务。",
};
const stateLabels: Record<string, [string, string]> = { idle: ["空闲", ""], running: ["执行中", "blue"], waiting: ["等你处理", "draft"], interrupted: ["已中断", "red"] };
const running = computed(() => Boolean(session.value?.running));
const pending = computed(() => session.value?.pendingCallId ?? null);
const profile = computed<ProfileId>(() => session.value?.profile ?? localProfile.value);
const workspace = computed(() => session.value ? session.value.workspace : localWorkspace.value);
const started = computed(() => agent.items.value.some(item => item.kind !== "artifact"));
const designing = computed(() => profile.value === "orchestrator");
const targets = computed(() => [
  ["已发布流程", releases.value],
  ["Workspace", services.value.map(service => service.name).filter(name => !releases.value.includes(name))],
] as const);
// 欢迎区直接列出可用的流程与专家（资料整理已有固定入口）；选择后与“专家”下拉框行为一致，并打开任务面板。
const quickTargets = computed(() => targets.value.flatMap(([kind, names]) => names.filter(name => name !== "document-brief-v1").map(name => ({ name, kind }))).slice(0, 3));
const time = (iso: string) => new Date(iso).toLocaleString("zh-CN", { month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hour12: false });
const text = (cause: unknown) => cause instanceof Error ? cause.message : String(cause);
watch(designing, value => { if (!value && side.value === "draft") side.value = "task"; }, { immediate: true });

let toastTimer: ReturnType<typeof setTimeout> | undefined;
function toast(note: string) {
  toastText.value = note;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => { toastText.value = ""; }, 2600);
}
async function loadTargets() {
  const [designs, listed] = await Promise.all([readCenter(host, "/api/designer/info", {}, lifetime.signal), readCenter(host, "/api/services", {}, lifetime.signal)]);
  releases.value = Array.isArray(designs.releases) ? designs.releases.filter((name): name is string => typeof name === "string") : [];
  services.value = Array.isArray(listed.services) ? listed.services.filter(isObject).map(item => ({ name: String(item.name), running: item.running === true })) : [];
  expertNames.value = Object.fromEntries((Array.isArray(listed.services)?listed.services:[]).filter(isObject).map(s=>[String(s.name),String(s.description || s.name)]));
}
async function brief() {
  if (starterBusy.value) return;
  starterBusy.value=true;
  try { await studio.startBrief(); await loadTargets(); } catch(cause){ error.value=text(cause); }
  finally { starterBusy.value=false; }
}
async function promptDesign() {
  await chooseProfile("orchestrator");
  message.value="我想设计一个流程，目标是";
  await nextTick(); document.querySelector<HTMLTextAreaElement>(".agent-composer textarea")?.focus();
}

async function openSession(id: string) {
  historyOpen.value=false;
  await agent.open(id);
  if (session.value?.id !== id) return;
  localProfile.value = session.value.profile;
  taskId.value = session.value?.selectedTaskId ?? null;
  pane.value = "chat";
}
async function newSession(next: ProfileId = profile.value) {
  const id = await agent.create(next, workspace.value);
  if (id) { message.value = ""; pane.value = "chat"; }
  return id;
}
// 会话开始前可直接切换类型；已开始的会话保持原类型，新建一个所选类型的会话。
async function chooseProfile(next: ProfileId) {
  if (next === profile.value) return;
  if (!session.value) { localProfile.value = next; return; }
  if (!started.value) { await agent.configure({ profile: next }); return; }
  if (await newSession(next)) toast("已新建" + profileLabels[next] + "会话");
}
async function chooseWorkspace(next: string | null) {
  if (next === workspace.value) return;
  if (taskPanel.value?.hasInput() && !host.confirm("切换后将清空尚未提交的任务输入。继续切换？")) return;
  if (next === "document-brief-v1" && !releases.value.includes(next)) {
    try {
      next = await studio.ensureBrief();
      await loadTargets();
    } catch (cause) { error.value = text(cause); return; }
  }
  taskId.value = null;
  if (session.value) await agent.configure({ workspace: next });
  else localWorkspace.value = next;
}
async function useTarget(name: string) {
  await chooseWorkspace(name);
  if (workspace.value === name) { side.value = "task"; pane.value = "side"; }
}
async function submit() {
  const original = message.value, content = original.trim(), origin = session.value?.id, selectedWorkspace = workspace.value, selectedId = taskId.value;
  if (!content || busy.value || running.value || sending.value || !info.value?.model.configured) return;
  sending.value = true;
  try {
    try { await draftPanel.value?.syncBeforeSend(); }
    catch (cause) { error.value = "草稿未同步，本条消息未发送：" + text(cause); side.value = "draft"; return; }
    if (session.value?.id !== origin || workspace.value !== selectedWorkspace || taskId.value !== selectedId) return;
    const id = origin ?? await agent.create(localProfile.value, selectedWorkspace, selectedId);
    if (!id || session.value?.id !== id || workspace.value !== selectedWorkspace || taskId.value !== selectedId) return;
    const accepted = await agent.send(original, selectedWorkspace && selectedId ? { workspace: selectedWorkspace, taskId: selectedId } : null);
    if (accepted && session.value?.id === id && message.value === original) message.value = "";
  } finally { sending.value = false; }
}
const fail = (cause: unknown) => { error.value = text(cause); };
// 从中心保存的草稿或已发布版本开始：新建编排会话，把草稿写入会话；旧设计对话记录作为上下文带入。
async function openDraft(from: { savedId: string } | { release: string }) {
  const original = message.value;
  const id = await agent.create("orchestrator", workspace.value, null, from);
  if (!id) return;
  if (message.value === original) message.value = "";
  taskId.value = null;
  side.value = "draft"; pane.value = "side";
}
const openSaved = (savedId: string) => openDraft({ savedId });
const openRelease = (release: string) => openDraft({ release });

// 链接参数只在进入时消费一次，随后从地址中去掉，刷新不会重复新建会话或载入。
function linkTarget(url: URL) {
  const params = url.searchParams;
  return { session: params.get("session"), release: params.get("release"), draft: params.get("draft"), workspace: params.get("workspace"), taskId: params.get("taskId") };
}
function keepSessionOnly() {
  const url = host.currentUrl(), id = session.value?.id;
  host.navigate(centerPages.chat + (id ? "?" + new URLSearchParams({ session: id }) : "") + url.hash, "replace");
}
async function syncRoute(initial = false) {
  let url = host.currentUrl();
  if (centerView(url.pathname) !== "chat") return;
  if (url.pathname !== centerPages.chat) { host.navigate(centerPages.chat + url.search + url.hash, "replace"); url = host.currentUrl(); }
  const target = linkTarget(url);
  const fresh = Boolean(target.release || target.draft || target.workspace);
  try {
    if (initial) {
      await agent.start(target.session, fresh);
      taskId.value = session.value?.selectedTaskId ?? null;
    }
    else if (target.session && target.session !== session.value?.id) await openSession(target.session);
    if (url.hash === "#task") side.value = "task";
    else if (url.hash === "#draft" && designing.value) side.value = "draft";
    if (target.release) await openRelease(target.release);
    else if (target.draft) await openSaved(target.draft);
    else if (target.workspace) {
      // 从任务链接进入：不改动已有会话，按所给 Workspace 准备一个问题解决会话（发送第一条消息时创建）。
      if (!/^[A-Za-z0-9][A-Za-z0-9_-]{0,63}$/.test(target.workspace) || (target.taskId !== null && !/^[A-Za-z0-9][A-Za-z0-9._-]{0,127}$/.test(target.taskId))) throw new Error("链接中的 Workspace 或 Task ID 无效。");
      if (!initial && session.value) agent.close();
      localProfile.value = "solver"; localWorkspace.value = target.workspace; taskId.value = target.taskId;
      side.value = "task"; pane.value = "side";
      if (!target.taskId && url.searchParams.has("asset")) {
        const ref=url.searchParams.get("asset"), group=url.searchParams.get("assetGroup");
        const doc=await readCenter(host,"/api/studio/preview",{ref,group},lifetime.signal);
        if (host.currentUrl().searchParams.get("asset") !== ref) return;
        if (typeof doc.text!=="string" || doc.truncated || doc.text.length>14500) throw new Error("材料过长或无法读取，请手动选择要提交的片段。");
        await nextTick();
        taskPanel.value?.setInput("请将以下材料整理成一份要点清晰的 Markdown 文件。\n\n材料：" + doc.name + "\n\n" + doc.text);
      }
    }
  } catch (cause) { error.value = text(cause); }
  if ((target.release || target.draft) && session.value) keepSessionOnly();
}
let stopNavigation: (() => void) | undefined;
let cached = false;
function protectInput(event: BeforeUnloadEvent) {
  if (!message.value.trim() && !taskPanel.value?.hasInput()) return;
  event.preventDefault();
  event.returnValue = true;
}
onDeactivated(() => { cached = true; });
onActivated(() => { if (cached) { cached = false; void agent.reloadInfo(); } });
onMounted(() => {
  window.addEventListener("beforeunload", protectInput);
  void loadTargets().catch(cause => { error.value = "版本与 Workspace 列表读取失败：" + text(cause); });
  void syncRoute(true);
  stopNavigation = host.onNavigate(() => { if (centerView(host.currentUrl().pathname) === "chat") void syncRoute(); });
});
onBeforeUnmount(() => { lifetime.abort(); stopNavigation?.(); clearTimeout(toastTimer); window.removeEventListener("beforeunload", protectInput); });
</script>

<template>
<AppBar :busy="busy" />
<main class="shell directory agent chat-page">
  <header class="page-head chat-head">
    <h1>{{ session?.title ?? "专家对话" }}</h1>
    <div class="actions">
      <UiButton class="history-trigger" :aria-expanded="historyOpen" @click="historyOpen=!historyOpen"><UiIcon name="clock"/>会话历史</UiButton>
      <UiButton :aria-pressed="showSettings" @click="showSettings = !showSettings"><UiIcon name="gear" />会话权限</UiButton>
    </div>
  </header>
  <p v-if="info?.settings.permissions.mode === 'auto'" class="agent-banner" role="status">当前为“写操作自动执行”：启动、停止、继续、重跑、发布等写操作不经确认直接提交（仍按 deny/ask 规则拦截，停止、继续、重跑仍核对确认时的 Run）。</p>
  <p v-if="error" class="form-error" role="alert">{{ error }}</p>
  <AgentSettings v-if="showSettings" :agent="agent" @close="showSettings = false" />

  <div class="switch" aria-label="页面视图">
    <button type="button" :aria-pressed="pane === 'chat'" @click="pane = 'chat'">对话</button>
    <button type="button" :aria-pressed="pane === 'side'" @click="pane = 'side'">工作面板</button>
  </div>
  <div class="chat-grid" :data-pane="pane" :data-task-focus="side==='task' && Boolean(workspace)">
    <aside class="panel agent-sessions" :class="{'history-open':historyOpen}" aria-label="会话">
      <div class="history-head"><h2>会话历史</h2><UiIcon name="clock"/></div>
      <UiButton class="history-new" variant="primary" :disabled="busy" @click="newSession(); historyOpen=false"><UiIcon name="edit"/>新会话</UiButton>
      <input v-if="sessions.length" v-model="historySearch" type="search" class="search-field" aria-label="搜索会话" placeholder="搜索会话">
      <p v-if="!visibleSessions.length" class="history-empty">{{sessions.length?'没有匹配的会话':'当前项目还没有会话'}}</p>
      <div v-for="item in visibleSessions" :key="item.id" class="agent-session" :aria-current="session?.id === item.id ? 'true' : undefined">
        <button type="button" class="agent-session-open" @click="openSession(item.id)">
          <span class="agent-session-title">{{ item.title }}</span>
          <span class="agent-session-meta"><span class="tag">{{ profileLabels[item.profile] ?? item.profile }}</span><span class="tag" :class="stateLabels[item.state]?.[1]">{{ stateLabels[item.state]?.[0] ?? item.state }}</span>{{ time(item.updatedAt) }}</span>
        </button>
        <button type="button" class="agent-session-delete" aria-label="删除会话" title="删除会话" @click="agent.remove(item.id)">×</button>
      </div>
      <div class="history-foot"><CenterLink href="/sinan"><UiIcon name="terminal"/>Runtime 历史会话 <UiIcon name="chevron-right"/></CenterLink></div>
    </aside>

    <section class="panel agent-chat chat-main" aria-label="对话">
      <AgentLog :agent="agent" :empty="placeholders[profile]" @show="panel => { side = panel; pane = 'side'; }">
        <template #empty><div class="chat-welcome">
          <div class="welcome-intro">
            <div class="welcome-copy">
              <p class="welcome-project"><span class="needle" aria-hidden="true"></span><span class="sr-only">当前项目：</span>{{ studio.name.value }}</p>
              <h2>{{ designing ? "想完成什么工作？" : "想解决什么问题？" }}</h2>
              <p>写下目标，或从下面的任务开始。</p>
            </div>
            <img class="welcome-compass" src="/sinan-compass.webp" alt="" width="660" height="440" decoding="async">
          </div>
          <section class="welcome-tasks" aria-labelledby="welcome-tasks-title">
            <h3 id="welcome-tasks-title">可以直接开始</h3>
            <ul class="welcome-actions">
              <li><button type="button" :disabled="busy || starterBusy" @click="brief"><span class="quick-icon document"><UiIcon name="file"/></span><strong>整理资料</strong><small>把材料整理成可下载的文档</small><UiIcon name="chevron-right"/></button></li>
              <li><button type="button" :disabled="busy" @click="promptDesign"><span class="quick-icon workflow"><UiIcon name="list-tree"/></span><strong>设计流程</strong><small>从目标编排执行步骤</small><UiIcon name="chevron-right"/></button></li>
              <li v-for="target in quickTargets" :key="target.name"><button type="button" :disabled="busy || running" @click="useTarget(target.name)">
                <span class="quick-icon expert"><UiIcon :name="target.kind === '已发布流程' ? 'versions' : 'server'"/></span><strong>{{ expertNames[target.name] || target.name }}</strong><small>{{ target.kind === "已发布流程" ? "已发布流程，提交任务输入后启动" : "专家，提交任务输入后启动" }}</small><UiIcon name="chevron-right"/></button></li>
            </ul>
          </section></div></template>
      </AgentLog>
      <form class="agent-composer" @submit.prevent="submit()">
        <textarea v-model="message" rows="2" maxlength="16000" :disabled="running" aria-label="对话输入"
          :placeholder="pending ? '直接回复会作为回答；待确认的操作会被拒绝并附上你的说明' : '描述任务目标，或写下想解决的问题…'"
          @keydown.enter.exact="event => { if (!event.isComposing && event.keyCode !== 229) { event.preventDefault(); submit(); } }"></textarea>
        <!-- 输入框底栏：先选“怎么处理”和“交给谁”，再发送；会话开始后两项与原先一样受 busy/running 约束。 -->
        <div class="composer-bar">
          <div class="chat-context">
            <div class="seg" role="group" aria-label="Agent 类型">
              <button v-for="(label, id) in profileLabels" :key="id" class="btn" type="button" :disabled="busy || running" :aria-pressed="profile === id" @click="chooseProfile(id)">{{ label }}</button>
            </div>
            <label class="chat-workspace"><span>专家</span>
              <select :value="workspace ?? ''" :disabled="busy || running" @change="chooseWorkspace(($event.target as HTMLSelectElement).value || null)">
                <option value="">通用助手</option>
                <option v-if="!releases.includes('document-brief-v1')" value="document-brief-v1">资料整理</option>
                <optgroup v-for="[label, names] in targets" :key="label" :label="label"><option v-for="name in names" :key="name" :value="name">{{ expertNames[name] || name }}</option></optgroup>
                <option v-if="workspace && !releases.includes(workspace) && !services.some(item => item.name === workspace)" :value="workspace">{{ workspace }}</option>
              </select></label>
          </div>
          <div class="composer-send">
            <UiButton v-if="running || pending" :disabled="busy && !running" @click="agent.cancel()">{{ running ? "停止" : "取消待处理" }}</UiButton>
            <span class="composer-model" v-if="info?.model.configured"><i></i>{{info.model.name}}</span>
            <CenterLink v-else-if="info" class="composer-model" :href="centerLinks.settings">配置对话模型后可发送 <UiIcon name="chevron-right"/></CenterLink>
            <small v-if="info?.model.configured && !running && !pending" class="composer-keys">Enter 发送 · Shift + Enter 换行</small>
            <UiButton type="submit" variant="send" :disabled="busy || running || sending || !message.trim() || !info?.model.configured"><UiIcon name="send" />发送</UiButton>
          </div>
        </div>
      </form>
    </section>

    <aside class="panel chat-side" aria-label="草稿与任务">
      <div class="side-tabs seg" role="tablist">
        <button class="btn" type="button" role="tab" :aria-selected="side==='project'" :aria-pressed="side==='project'" @click="side='project'">项目</button>
        <button v-if="designing" class="btn" type="button" role="tab" :aria-selected="side === 'draft'" :aria-pressed="side === 'draft'" @click="side = 'draft'"><UiIcon name="list-tree" />流程草稿</button>
        <button class="btn" type="button" role="tab" :aria-selected="side === 'task'" :aria-pressed="side === 'task'" @click="side = 'task'"><UiIcon name="tasklist" />任务</button>
      </div>
      <ProjectContext v-if="side==='project'"/>
      <DraftPanel v-if="designing" v-show="side === 'draft'" ref="draftPanel" :agent="agent" :saved="saved" :releases="releases"
        @toast="toast" @open-saved="id => openSaved(id).catch(fail)" @published="() => loadTargets().catch(fail)" @refresh-releases="loadTargets().catch(fail)" />
      <TaskPanel v-show="side === 'task'" ref="taskPanel" v-model:task-id="taskId" :workspace="workspace" :releases="releases" :recent="recent" @toast="toast" />
    </aside>
  </div>
  <div class="toast" :class="{ show: toastText }" role="status" aria-live="polite">{{ toastText }}</div>
</main>
</template>

// 浏览器、中心静态资源和 WebView 深链使用相同的页面地址。
// 设计对话、控制对话与编排 Agent 已合并为 /chat；旧地址仍指向同一页面，由页面改写为 /chat。
export const centerPages = {
  home: "/", chat: "/chat", settings: "/settings", tasks: "/tasks", flows: "/flows", models: "/models", assets: "/assets", console: "/console", runtime: "/sinan",
} as const;
const legacyChat = ["/designer", "/agent"] as const;

export const centerViews = {
  "/published": "publication",
  [centerPages.home]: "chat",
  [centerPages.console]: "console",
  [centerPages.assets]: "assets",
  [centerPages.runtime]: "runtime",
  [centerPages.chat]: "chat",
  [legacyChat[0]]: "chat",
  [legacyChat[1]]: "chat",
  [centerPages.settings]: "settings",
  [centerPages.tasks]: "tasks",
  "/tasks/session": "taskSession",
  "/tasks/workspace": "workspaceTasks",
  [centerPages.flows]: "flows",
  [centerPages.models]: "models",
} as const;

export const centerLinks = centerPages;

export const mainNavigation = [
  { label: "对话", href: centerPages.chat, key: "chat", icon: "comment-discussion" },
  { label: "流程", href: centerPages.flows, key: "flows", icon: "list-tree" },
  { label: "任务", href: centerPages.tasks, key: "tasks", icon: "tasklist" },
  { label: "资产", href: centerPages.assets, key: "assets", icon: "folder" },
] as const;

export function activeNavigation(url: URL) {
  if (url.pathname === centerPages.assets) return "assets";
  if (url.pathname === centerPages.runtime) return "chat";
  if (url.pathname === centerPages.models) return "models";
  if (url.pathname === centerPages.tasks || url.pathname === "/tasks/workspace" || url.pathname === "/tasks/session") return "tasks";
  if (url.pathname === centerPages.flows) return "flows";
  if (centerView(url.pathname) === "chat") return "chat";
}

// 打开对话页并选定 Workspace；给出 Task 时任务面板直接展示该任务，否则展示新任务输入。
export function taskLink(workspace: string, taskId?: string, sessionId?: string) {
  if (sessionId) return "/tasks/session?" + new URLSearchParams({ id: sessionId });
  const query = new URLSearchParams({ workspace });
  if (taskId) query.set("taskId", taskId);
  return centerPages.chat + "?" + query + "#task";
}

// 新建编排会话，并把已发布版本载入为草稿。
export function editFlowLink(release: string) {
  return centerPages.chat + "?" + new URLSearchParams({ release }) + "#draft";
}

export function modelSettingsLink(model?: string) {
  return centerPages.settings + "?" + new URLSearchParams(model === undefined ? { newModel: "1" } : { model });
}

export function centerView(path: string) {
  if (Object.hasOwn(centerViews, path)) return centerViews[path as keyof typeof centerViews];
  return undefined;
}

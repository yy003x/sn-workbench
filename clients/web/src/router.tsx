import { createRouter, type RouterHistory } from "@tanstack/react-router";
import { agentsRoute } from "./routes/agents";
import { newSessionRoute } from "./routes/new-session";
import { rootRoute } from "./routes/root";
import { sessionDetailRoute } from "./routes/session-detail";
import { sessionsRoute } from "./routes/sessions";
import { settingsRoute } from "./routes/settings";

/** 五个页面：会话列表、新建、会话详情、执行器、设置（在代码里定义，不用文件路由插件）。 */
export const routeTree = rootRoute.addChildren([sessionsRoute, newSessionRoute, sessionDetailRoute, agentsRoute, settingsRoute]);

export function createAppRouter(history?: RouterHistory) {
  return createRouter({
    routeTree,
    history,
    defaultPreload: "intent",
    scrollRestoration: true,
  });
}

declare module "@tanstack/react-router" {
  interface Register {
    router: ReturnType<typeof createAppRouter>;
  }
}

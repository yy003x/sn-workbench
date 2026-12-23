/** TUI 的根组件：会话列表、会话详情、新建会话三个界面。 */
import { useCallback, useState } from "react";
import { useApp, useWindowSize } from "ink";
import type { ServiceClient, SubscribeFn } from "../lib/io.js";
import { NewSession } from "./new-session.js";
import { SessionDetail } from "./session-detail.js";
import { SessionList } from "./session-list.js";

export interface AppProps {
  client: ServiceClient;
  subscribe: SubscribeFn;
  /** 新建会话时工作区的默认值。 */
  cwd: string;
  /** Markdown 是否上色。 */
  color: boolean;
  /** 会话列表的刷新间隔，默认 2 秒。 */
  pollMs?: number;
  /** 固定窗口大小（测试用），默认跟随终端。 */
  size?: { columns: number; rows: number };
  /** 一打开就显示的界面（测试用）。 */
  initial?: Screen;
}

export type Screen = { name: "list" } | { name: "detail"; id: string } | { name: "new" };

export function App({ client, subscribe, cwd, color, pollMs = 2000, size, initial }: AppProps) {
  const { exit } = useApp();
  const window = useWindowSize();
  const columns = size?.columns ?? window.columns;
  const rows = size?.rows ?? window.rows;
  const [screen, setScreen] = useState<Screen>(initial ?? { name: "list" });
  const [recent, setRecent] = useState<readonly string[]>([]);

  const toList = useCallback(() => setScreen({ name: "list" }), []);
  const onWorkspaces = useCallback((workspaces: string[]) => {
    setRecent((prev) => (prev.length === workspaces.length && prev.every((w, i) => w === workspaces[i]) ? prev : workspaces));
  }, []);

  switch (screen.name) {
    case "detail":
      return (
        <SessionDetail
          key={screen.id}
          id={screen.id}
          client={client}
          subscribe={subscribe}
          rows={rows}
          columns={columns}
          color={color}
          onBack={toList}
        />
      );
    case "new":
      return (
        <NewSession
          client={client}
          cwd={cwd}
          recentWorkspaces={recent}
          rows={rows}
          columns={columns}
          onCancel={toList}
          onCreated={(id) => setScreen({ name: "detail", id })}
        />
      );
    default:
      return (
        <SessionList
          client={client}
          pollMs={pollMs}
          rows={rows}
          columns={columns}
          onOpen={(id) => setScreen({ name: "detail", id })}
          onNew={() => setScreen({ name: "new" })}
          onQuit={() => exit()}
          onWorkspaces={onWorkspaces}
        />
      );
  }
}

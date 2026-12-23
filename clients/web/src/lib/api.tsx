import { createWorkbenchClient, isApiError, type WorkbenchClient } from "@snw/api-client";
import { MutationCache, QueryCache, QueryClient } from "@tanstack/react-query";
import { createContext, useContext, useSyncExternalStore, type ReactNode } from "react";

/** 浏览器里的客户端：同源请求，cookie 由浏览器自动带上。 */
export function browserClient(): WorkbenchClient {
  return createWorkbenchClient({ baseUrl: window.location.origin });
}

const ApiContext = createContext<WorkbenchClient | null>(null);

export function ApiProvider({ client, children }: { client: WorkbenchClient; children: ReactNode }) {
  return <ApiContext.Provider value={client}>{children}</ApiContext.Provider>;
}

export function useApi(): WorkbenchClient {
  const client = useContext(ApiContext);
  if (!client) throw new Error("缺少 ApiProvider");
  return client;
}

/** 接口返回过 401：整个界面换成登录提示页。 */
class AuthState {
  private unauthorized = false;
  private listeners = new Set<() => void>();

  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  get = () => this.unauthorized;

  set(value: boolean) {
    if (this.unauthorized === value) return;
    this.unauthorized = value;
    for (const listener of this.listeners) listener();
  }
}

export const authState = new AuthState();

export function useUnauthorized(): boolean {
  return useSyncExternalStore(authState.subscribe, authState.get, authState.get);
}

function noteError(error: unknown) {
  if (isApiError(error, 401)) authState.set(true);
}

/** 4xx 是确定的结果，重试没有意义。 */
function shouldRetry(failureCount: number, error: unknown): boolean {
  if (isApiError(error) && error.status >= 400 && error.status < 500) return false;
  return failureCount < 2;
}

export function createQueryClient(): QueryClient {
  return new QueryClient({
    queryCache: new QueryCache({ onError: noteError }),
    mutationCache: new MutationCache({ onError: noteError }),
    defaultOptions: {
      queries: { retry: shouldRetry, staleTime: 2_000, refetchOnWindowFocus: true },
      mutations: { retry: false },
    },
  });
}

/** 查询的 key。会话相关的都以 "sessions" 或 "session" 开头，方便整体失效。 */
export const queryKeys = {
  health: ["health"] as const,
  config: ["config"] as const,
  agents: ["agents"] as const,
  sessions: ["sessions"] as const,
  sessionList: (filters: object) => ["sessions", "list", filters] as const,
  attention: ["sessions", "attention"] as const,
  session: (id: string) => ["session", id] as const,
  dirs: (path: string, hidden: boolean) => ["dirs", path, hidden] as const,
};

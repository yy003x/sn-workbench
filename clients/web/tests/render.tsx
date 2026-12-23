import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { render, type RenderOptions } from "@testing-library/react";
import type { ReactElement, ReactNode } from "react";
import type { WorkbenchClient } from "@snw/api-client";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiProvider } from "@/lib/api";

/** 只实现测试用到的方法；调用没实现的方法会抛错，方便发现遗漏。 */
export function fakeClient(methods: Partial<WorkbenchClient> = {}): WorkbenchClient {
  return new Proxy(methods as WorkbenchClient, {
    get(target, key) {
      if (key in target) return target[key as keyof WorkbenchClient];
      if (key === "then") return undefined;
      return () => {
        throw new Error(`fakeClient 没有实现 ${String(key)}`);
      };
    },
  });
}

export function renderWithProviders(
  ui: ReactElement,
  { client = fakeClient(), ...options }: { client?: WorkbenchClient } & Omit<RenderOptions, "wrapper"> = {},
) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  const Wrapper = ({ children }: { children: ReactNode }) => (
    <ApiProvider client={client}>
      <QueryClientProvider client={queryClient}>
        <TooltipProvider delayDuration={0}>{children}</TooltipProvider>
      </QueryClientProvider>
    </ApiProvider>
  );
  return { queryClient, ...render(ui, { wrapper: Wrapper, ...options }) };
}

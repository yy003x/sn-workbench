import { QueryClientProvider } from "@tanstack/react-query";
import { RouterProvider } from "@tanstack/react-router";
import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import { TooltipProvider } from "@/components/ui/tooltip";
import { ApiProvider, browserClient, createQueryClient } from "@/lib/api";
import { applyTheme, watchSystemTheme } from "@/lib/theme";
import { createAppRouter } from "./router";
import "./index.css";

applyTheme();
watchSystemTheme();

const client = browserClient();
const queryClient = createQueryClient();
const router = createAppRouter();

createRoot(document.getElementById("root")!).render(
  <StrictMode>
    <ApiProvider client={client}>
      <QueryClientProvider client={queryClient}>
        <TooltipProvider delayDuration={300}>
          <RouterProvider router={router} />
        </TooltipProvider>
      </QueryClientProvider>
    </ApiProvider>
  </StrictMode>,
);

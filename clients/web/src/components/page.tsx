import { CircleAlertIcon } from "lucide-react";
import type { ReactNode } from "react";
import { Alert, AlertDescription, AlertTitle } from "@/components/ui/alert";
import { errorMessage, isApiError } from "@snw/api-client";
import { errorCodeLabel } from "@/lib/format";
import { cn } from "@/lib/utils";

/** 页面顶部的标题栏。 */
export function PageHeader({ title, description, actions }: { title: ReactNode; description?: ReactNode; actions?: ReactNode }) {
  return (
    <header className="flex min-h-12 shrink-0 items-center gap-3 border-b px-4 py-2">
      <div className="min-w-0 flex-1">
        <h1 className="truncate text-sm font-semibold">{title}</h1>
        {description && <div className="truncate text-xs text-muted-foreground">{description}</div>}
      </div>
      {actions && <div className="flex shrink-0 items-center gap-2">{actions}</div>}
    </header>
  );
}

/** 可滚动的页面内容区。 */
export function PageBody({ children, className }: { children: ReactNode; className?: string }) {
  return <div className={cn("min-h-0 flex-1 overflow-y-auto", className)}>{children}</div>;
}

/** 接口错误：显示服务返回的 detail 和错误码。 */
export function ErrorAlert({ error, title = "出错了", className }: { error: unknown; title?: string; className?: string }) {
  if (!error) return null;
  return (
    <Alert variant="destructive" className={className}>
      <CircleAlertIcon />
      <AlertTitle>{title}</AlertTitle>
      <AlertDescription>
        <p className="break-words">{errorMessage(error)}</p>
        {isApiError(error) && error.code && error.code !== "network_error" && (
          <p className="text-xs opacity-80">
            {errorCodeLabel(error.code) && `${errorCodeLabel(error.code)} · `}
            <span className="font-mono">{error.code}</span>
          </p>
        )}
      </AlertDescription>
    </Alert>
  );
}

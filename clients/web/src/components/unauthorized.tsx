import { useQueryClient } from "@tanstack/react-query";
import { KeyRoundIcon, RotateCwIcon } from "lucide-react";
import { Button } from "@/components/ui/button";
import { authState } from "@/lib/api";
import { CopyButton } from "./copy-button";

const OPEN_COMMAND = "sn-workbench open";

/** 接口返回 401 时整页显示：网页要用一次性登录码登录，登录码由 `sn-workbench open` 申请。 */
export function UnauthorizedPage() {
  const queryClient = useQueryClient();
  return (
    <main className="flex min-h-svh items-center justify-center bg-background p-6">
      <div className="w-full max-w-md space-y-5 rounded-xl border bg-card p-6 shadow-sm">
        <div className="flex items-center gap-3">
          <span className="flex size-10 items-center justify-center rounded-full bg-muted">
            <KeyRoundIcon className="size-5" aria-hidden />
          </span>
          <div>
            <h1 className="text-base font-semibold">需要登录</h1>
            <p className="text-sm text-muted-foreground">这个浏览器还没有登录 sn-workbench，或者登录已经失效。</p>
          </div>
        </div>
        <div className="space-y-2 text-sm">
          <p>在终端里运行：</p>
          <div className="flex items-center gap-2 rounded-md border bg-muted/50 px-3 py-2">
            <code className="flex-1 font-mono text-sm">{OPEN_COMMAND}</code>
            <CopyButton text={OPEN_COMMAND} tooltip="复制命令" />
          </div>
          <p className="text-muted-foreground">
            它会申请一次性的登录码，并用浏览器打开登录网址。服务换了 token 之后，之前的登录会自动失效。
          </p>
        </div>
        <Button
          variant="outline"
          className="w-full"
          onClick={() => {
            authState.set(false);
            void queryClient.invalidateQueries();
          }}
        >
          <RotateCwIcon data-icon="inline-start" />
          已经登录，重试
        </Button>
      </div>
    </main>
  );
}

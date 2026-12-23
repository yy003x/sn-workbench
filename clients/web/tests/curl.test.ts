import { describe, expect, it } from "vitest";
import {
  cancelCurl,
  createSessionBody,
  createSessionCurl,
  createTurnCurl,
  decideCurl,
  eventsCurl,
  getSessionCurl,
  patchSessionCurl,
  shellQuote,
} from "@/lib/curl";

const SOCKET = "/Users/me/.sn/workbench/workbench.sock";

describe("curl 文本", () => {
  it("用单引号包住参数，内部的单引号写成 '\\''", () => {
    expect(shellQuote("plain")).toBe("'plain'");
    expect(shellQuote("it's")).toBe(`'it'\\''s'`);
    expect(shellQuote("$HOME `x` \"y\"")).toBe(`'$HOME \`x\` "y"'`);
  });

  it("请求体按固定顺序排列，去掉没填的字段", () => {
    expect(
      Object.keys(
        createSessionBody({
          prompt: "p",
          title: "  t  ",
          mode: "ask",
          effort: "high",
          model: "m",
          workspace: "/w",
          agent: "a",
        }),
      ),
    ).toEqual(["agent", "workspace", "model", "effort", "mode", "title", "prompt"]);
    expect(createSessionBody({ agent: "a", workspace: "/w", title: " ", prompt: "  " })).toEqual({ agent: "a", workspace: "/w" });
  });

  it("新建会话：有指令时同步等待，没有指令时只创建", () => {
    expect(createSessionCurl(SOCKET, { agent: "mock", workspace: "/tmp/ws", mode: "read-only", prompt: "第一行\n第二行" })).toBe(
      [
        `curl -sS --unix-socket '${SOCKET}' \\`,
        `  -X POST 'http://local/api/sessions?wait=10m' \\`,
        `  -H 'Content-Type: application/json' \\`,
        `  -d '{"agent":"mock","workspace":"/tmp/ws","mode":"read-only","prompt":"第一行\\n第二行"}'`,
      ].join("\n"),
    );
    expect(createSessionCurl(SOCKET, { agent: "mock", workspace: "/tmp/ws" })).toContain(`-X POST 'http://local/api/sessions' \\`);
  });

  it("不知道 socket 路径时用默认数据目录（由 shell 展开 $HOME）", () => {
    expect(getSessionCurl(undefined, "ses_1")).toBe(
      `curl -sS --unix-socket "$HOME/.sn/workbench/workbench.sock" 'http://local/api/sessions/ses_1'`,
    );
  });

  it("追问、事件流、修改、取消、审批", () => {
    expect(createTurnCurl(SOCKET, "ses_1", "继续")).toBe(
      [
        `curl -sS --unix-socket '${SOCKET}' \\`,
        `  -X POST 'http://local/api/sessions/ses_1/turns?wait=10m' \\`,
        `  -H 'Content-Type: application/json' \\`,
        `  -d '{"prompt":"继续"}'`,
      ].join("\n"),
    );
    expect(eventsCurl(SOCKET, "ses_1")).toBe(
      [
        `curl -sSN --unix-socket '${SOCKET}' \\`,
        `  -H 'Accept: text/event-stream' \\`,
        `  'http://local/api/sessions/ses_1/events'`,
      ].join("\n"),
    );
    expect(patchSessionCurl(SOCKET, "ses_1", { model: "mock-large" })).toContain(`-X PATCH 'http://local/api/sessions/ses_1'`);
    expect(patchSessionCurl(SOCKET, "ses_1", { model: "mock-large" })).toContain(`-d '{"model":"mock-large"}'`);
    expect(cancelCurl(SOCKET, "ses_1")).toContain(`-X POST 'http://local/api/sessions/ses_1/cancel'`);
    expect(cancelCurl(SOCKET, "ses_1")).toContain(`-d '{}'`);
    expect(decideCurl(SOCKET, "ses_1", "prm_1", "allow-once")).toContain(`'http://local/api/sessions/ses_1/permissions/prm_1'`);
    expect(decideCurl(SOCKET, "ses_1", "prm_1", "allow-once")).toContain(`-d '{"optionId":"allow-once"}'`);
  });

  it("不含 token 或 Authorization", () => {
    const all = [
      createSessionCurl(SOCKET, { agent: "a", workspace: "/w", prompt: "x" }),
      createTurnCurl(SOCKET, "s", "x"),
      eventsCurl(SOCKET, "s"),
      cancelCurl(SOCKET, "s"),
    ].join("\n");
    expect(all).not.toMatch(/authorization|bearer|token/i);
  });
});

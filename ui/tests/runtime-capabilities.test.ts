import assert from "node:assert/strict";
import test from "node:test";
import {
  activeRuntimeRunId,
  conversationSubmitAvailability,
  requiresStopBeforeDelete,
  runtimeActionAvailability,
  sessionDeleteAvailability,
  sessionSubmitBlock,
  taskStopAvailability,
  validationMessages
} from "../src/runtimeCapabilities.ts";
import type { RuntimeChoice, RuntimeConfigPayload } from "../src/types.ts";

function runtime(
  state: "supported" | "unknown" | "unsupported",
  profile: RuntimeChoice | null = { id: "cx" }
): RuntimeConfigPayload {
  return {
    effective: { profile },
    service: {
      capabilities: {
        conversation_submit: {
          state,
          available: state === "supported",
          confirmed: state !== "unknown"
        }
      }
    }
  };
}

test("supported 允许发送且不显示 warning", () => {
  assert.deepEqual(conversationSubmitAvailability(runtime("supported")), {
    state: "supported",
    blocked: false,
    warning: false,
    message: ""
  });
});

test("unknown 阻止写入并显示原因", () => {
  const result = conversationSubmitAvailability(runtime("unknown"));
  assert.equal(result.blocked, true);
  assert.equal(result.warning, true);
  assert.match(result.message, /检查后再发送/);
});

test("unsupported 阻止发送", () => {
  const result = conversationSubmitAvailability(runtime("unsupported"));
  assert.equal(result.blocked, true);
  assert.equal(result.warning, false);
});

test("停止和删除能力 unknown 时安全阻断", () => {
  const payload = runtime("supported");
  payload.service!.capabilities!.task_stop = {
    state: "unknown",
    available: true,
    confirmed: false
  };
  payload.service!.capabilities!.session_delete = {
    state: "unknown",
    available: true,
    confirmed: false
  };

  for (const action of ["task_stop", "session_delete"] as const) {
    const result = runtimeActionAvailability(payload, action);
    assert.equal(result.blocked, true);
    assert.equal(result.warning, true);
    assert.ok(result.message);
  }
});

test("历史读取异常只提示，不阻断消息发送", () => {
  const payload = runtime("supported");
  payload.service!.capabilities!.history_read = {
    state: "unsupported",
    available: false,
    confirmed: true
  };

  assert.equal(runtimeActionAvailability(payload, "history_read").blocked, true);
  assert.equal(conversationSubmitAvailability(payload).blocked, false);
});

test("effective profile 为 null 时阻止发送", () => {
  const result = conversationSubmitAvailability(runtime("supported", null));
  assert.equal(result.blocked, true);
  assert.match(result.message, /Profile/);
});

test("effective 对象缺少 profile 时也阻止发送", () => {
  const payload = runtime("supported");
  payload.effective = {};
  const result = conversationSubmitAvailability(payload);
  assert.equal(result.blocked, true);
  assert.match(result.message, /Profile/);
});

test("逐条选择的 ready Profile 可覆盖不可用的全局默认值", () => {
  const payload = runtime("supported", null);
  assert.equal(conversationSubmitAvailability(payload, true).blocked, false);
  assert.equal(conversationSubmitAvailability(payload, false).blocked, true);
});

test("Tmux 不可用不会影响 Session 消息发送", () => {
  const payload = runtime("supported");
  payload.service!.capabilities!.interactive_start = {
    state: "unsupported",
    available: false,
    confirmed: true
  };
  assert.equal(conversationSubmitAvailability(payload).blocked, false);
  assert.equal(runtimeActionAvailability(payload, "interactive_start").blocked, true);
});

test("活动会话删除同时受停止能力约束，空闲会话不受影响", () => {
  const payload = runtime("supported");
  payload.service!.capabilities!.session_delete = {
    state: "supported",
    available: true,
    confirmed: true
  };
  payload.service!.capabilities!.task_stop = {
    state: "unsupported",
    available: false,
    confirmed: true
  };
  const remove = runtimeActionAvailability(payload, "session_delete");
  const stop = runtimeActionAvailability(payload, "task_stop");

  assert.equal(sessionDeleteAvailability(remove, stop, true).blocked, true);
  assert.equal(sessionDeleteAvailability(remove, stop, false).blocked, false);
});

test("暂停、阻塞和待对账会话删除前仍需停止", () => {
  for (const state of [
    "running",
    "paused",
    "blocked",
    "needs_reconciliation"
  ]) {
    assert.equal(requiresStopBeforeDelete(state), true, state);
  }
  assert.equal(requiresStopBeforeDelete("completed"), false);
  assert.equal(requiresStopBeforeDelete("failed"), false);
});

test("停止优先解析已有 Run ID，活动任务无 Run ID 时安全阻断", () => {
  assert.equal(activeRuntimeRunId({
    active_run: null,
    runtime_status: { run_id: "run-status" },
    pending_turns: [{ run_id: "run-pending" }]
  }), "run-status");
  assert.equal(activeRuntimeRunId({
    active_run: null,
    runtime_status: {},
    pending_turns: [{ run_id: "run-pending" }]
  }), "run-pending");

  const capability = runtimeActionAvailability({
    service: {
      capabilities: {
        task_stop: {
          state: "supported",
          available: true,
          confirmed: true
        }
      }
    }
  }, "task_stop");
  assert.equal(taskStopAvailability(capability, true, "").blocked, true);
  assert.equal(taskStopAvailability(capability, true, "run-1").blocked, false);
});

test("validation results 中的 message 会被完整提取并去重", () => {
  assert.deepEqual(validationMessages({
    results: [
      { ok: true, message: "执行器可用" },
      { ok: false, message: "执行器不可用" },
      { ok: true, message: "执行器可用" }
    ]
  }), ["执行器可用", "执行器不可用"]);
});

test("native_tui and paused/reconciliation sessions cannot send managed turns", () => {
  assert.match(sessionSubmitBlock({ session_id: "s", interface: "native_tui" }), /native_tui/);
  for (const state of ["paused", "needs_reconciliation"]) {
    assert.match(sessionSubmitBlock({ session_id: "s", pending_turns: [{ run_id: "r", state }] }), /不会自动/);
  }
  assert.equal(sessionSubmitBlock({ session_id: "s", interface: "managed", state: "idle" }), "");
});

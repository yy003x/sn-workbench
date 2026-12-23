/** 测试里常用的轮次脚本，行为仿照 mock 执行器的同名场景。不参与构建。 */
import type { FakeTurn } from "./fake.js";

export const EDIT_TOOL = {
  toolCallId: "edit-1",
  title: "Edit /tmp/snw-test/ws/mock.txt",
  kind: "edit",
  status: "pending",
  locations: [{ path: "/tmp/snw-test/ws/mock.txt" }],
  rawInput: { path: "/tmp/snw-test/ws/mock.txt", content: "written by snw-mock-agent\n" },
};

/** edit-in：申请编辑 mock.txt；允许后回复 allowed，拒绝后回复 rejected，都以 end_turn 结束。 */
export async function editInScript(turn: FakeTurn): Promise<void> {
  turn.start();
  turn.tool(EDIT_TOOL.toolCallId, EDIT_TOOL, true);
  const decision = await turn.ask(EDIT_TOOL);
  if (decision === null || turn.isCanceled) return;
  if (decision.startsWith("reject")) {
    turn.tool(EDIT_TOOL.toolCallId, { status: "failed" });
    turn.text(`edit-in: rejected (${decision})`);
  } else {
    turn.tool(EDIT_TOOL.toolCallId, { status: "completed" });
    turn.text(`edit-in: allowed (${decision}); wrote mock.txt`);
  }
  turn.finish("succeeded", { stop_reason: "end_turn" });
}

/** slow：每 10 毫秒输出一行 `tick N`，直到被取消。 */
export async function slowScript(turn: FakeTurn): Promise<void> {
  turn.start();
  for (let tick = 0; !turn.isCanceled && !turn.finished; tick++) {
    turn.text(`tick ${tick}\n`);
    await Promise.race([turn.canceled, new Promise((resolve) => setTimeout(resolve, 10))]);
  }
}

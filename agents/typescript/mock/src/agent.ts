/** 指令第一行写 scenario:<名称> 选择场景，不写时为 echo。T3 实现全部场景。 */
export function scenarioOf(prompt: string): string {
  const first = prompt.split("\n", 1)[0]?.trim() ?? "";
  return first.startsWith("scenario:") ? first.slice("scenario:".length).trim() : "echo";
}

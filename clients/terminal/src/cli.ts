/** 入口逻辑：返回进程退出码。尚未实现时输出提示，以 2 退出。 */
export function main(_argv: string[], stderr: { write(s: string): unknown } = process.stderr): number {
  stderr.write("未实现\n");
  return 2;
}

/** `sn-workbench run` 的入口：解析参数，再执行。 */
import type { TerminalIo } from "../lib/io.js";
import { parseRunArgs, RUN_USAGE } from "./args.js";
import { EXIT_OK, EXIT_USAGE, runCommand } from "./run.js";

export async function runMain(argv: readonly string[], io: TerminalIo): Promise<number> {
  const parsed = parseRunArgs(argv);
  if (parsed.kind === "help") {
    io.stdout.write(RUN_USAGE);
    return EXIT_OK;
  }
  if (parsed.kind === "error") {
    io.stderr.write(`sn-workbench run：${parsed.message}\n\n${RUN_USAGE}`);
    return EXIT_USAGE;
  }
  return runCommand(parsed.options, io);
}

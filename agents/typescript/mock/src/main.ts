#!/usr/bin/env node
import { runStdioAgent } from "@snw/agent-kit";
import { configFromEnv, createMockAgent } from "./agent.js";

const mock = createMockAgent(configFromEnv());
await runStdioAgent(() => mock.app, mock.tap);
// 客户端关闭了 stdin：不等未完成的轮次，直接退出。
process.exit(0);

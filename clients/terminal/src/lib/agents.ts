/** 执行器的可选值：模型、推理强度来自探测结果，权限档来自 Agent.modes（和网页的规则一致）。 */
import { TIERS, type Agent, type ConfigOption, type Tier } from "@snw/api-client";

/** 执行器探测到的某一类配置项：model（模型）或 thought_level（推理强度）。 */
export function configOption(agent: Agent | undefined, category: "model" | "thought_level"): ConfigOption | undefined {
  return agent?.config_options.find((option) => option.category === category && option.options.length > 0);
}

/** 取值对应的显示名；找不到时原样显示。 */
export function valueName(option: ConfigOption | undefined, value: string | null | undefined): string | null {
  if (!value) return null;
  return option?.options.find((o) => o.value === value)?.name ?? value;
}

/** 执行器开放的权限档，按从严到宽排列。 */
export function agentTiers(agent: Agent | undefined): Tier[] {
  if (!agent) return [];
  return TIERS.filter((tier) => agent.modes.includes(tier));
}

/** 换执行器后保留仍然可用的权限档，否则选最严的一档。 */
export function pickTier(agent: Agent | undefined, current: Tier | null): Tier | null {
  const tiers = agentTiers(agent);
  if (current && tiers.includes(current)) return current;
  return tiers[0] ?? null;
}

/** 默认选中的执行器：第一个可用的。 */
export function defaultAgent(agents: readonly Agent[]): Agent | undefined {
  return agents.find((agent) => agent.available) ?? agents[0];
}

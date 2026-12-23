import { TIERS, type Agent, type ConfigOption, type Tier } from "@snw/api-client";

/** 选择框里「用执行器的默认值」这一项的值。 */
export const DEFAULT_OPTION = "__default__";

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

/** 执行器可用、并且至少开放了一个权限档：只有这样才能用来新建会话。 */
export function isUsable(agent: Agent | undefined): boolean {
  return Boolean(agent?.available) && agentTiers(agent).length > 0;
}

/**
 * 执行器没有可用权限档的原因。服务层只会因为 policy.allow_full_access 去掉 full-access，
 * 所以配置没有允许完全访问时，说明它只开放了（或者一个也没开放）完全访问。
 */
export function noTierReason(allowFullAccess: boolean | undefined): string {
  return allowFullAccess === false
    ? "它没有开放完全访问以外的权限档，而服务配置没有允许完全访问（policy.allow_full_access）。"
    : "注册表没有为它开放任何权限档。";
}

/** 默认选中的执行器：第一个能用的；都不能用时选第一个可用的。 */
export function defaultAgent(agents: readonly Agent[]): Agent | undefined {
  return agents.find((agent) => isUsable(agent)) ?? agents.find((agent) => agent.available) ?? agents[0];
}

import type { SqueezeRules, StageCode } from "../../contract/index.ts";

/** 阶段的中文名，取自块里带的规则；规则里没有时退回代码。 */
export function stageLabel(rules: SqueezeRules, code: StageCode): string {
  return rules.stages.find((stage) => stage.code === code)?.label ?? code;
}

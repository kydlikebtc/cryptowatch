import type { SqueezeCandidate, SqueezeRules } from "../../contract/index.ts";

/** 没取到数据的因子名称，顺序同因子；旧快照没有这项记录为 null。 */
export function missingLabels(c: SqueezeCandidate, rules: SqueezeRules): readonly string[] | null {
  return c.missing_factors?.map((key) => rules.factors[key].label) ?? null;
}

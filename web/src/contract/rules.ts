import { z } from "zod";

import {
  CrossPrioSchema,
  NonNegInt,
  NonNegNumber,
  PositiveInt,
  PositiveNumber,
  Score,
  StageCodeSchema,
} from "./primitives.ts";

/** 阈值分档：按数组顺序取第一个命中的档。 */
export const ScoreTierSchema = z.object({
  threshold: z.number(),
  score: NonNegInt,
});
export type ScoreTier = z.infer<typeof ScoreTierSchema>;

const Tiers = z.array(ScoreTierSchema).min(1);

export const IntervalScoreSchema = z.object({
  interval_h: PositiveInt,
  score: NonNegInt,
});

export const F1RuleSchema = z.object({
  label: z.string(),
  no_spot_score: NonNegInt,
  interval_scores: z.array(IntervalScoreSchema),
});

export const F2RuleSchema = z.object({
  label: z.string(),
  max_oi_m: NonNegNumber,
  ratio_lt: Tiers,
});

export const F3RuleSchema = z.object({
  label: z.string(),
  doi_gte: Tiers,
});

export const F4RuleSchema = z.object({
  label: z.string(),
  funding_lte: Tiers,
  basis_lte_pct: z.number(),
  basis_bonus: NonNegInt,
});

export const F5RuleSchema = z.object({
  label: z.string(),
  ls_div_gte: Tiers,
  glb_ls_lt: z.number(),
  glb_ls_bonus: NonNegInt,
});

export const F6RuleSchema = z.object({
  label: z.string(),
  max_3d_gte: Tiers,
  dd_7d_min_pct: z.number(),
  dd_7d_max_pct: z.number(),
  dd_bonus: NonNegInt,
});

export const FactorRulesSchema = z.object({
  f1: F1RuleSchema,
  f2: F2RuleSchema,
  f3: F3RuleSchema,
  f4: F4RuleSchema,
  f5: F5RuleSchema,
  f6: F6RuleSchema,
});
export type FactorRules = z.infer<typeof FactorRulesSchema>;

export const StageThresholdsSchema = z.object({
  pumping_chg_24h_gte: z.number(),
  ignite_chg_24h_gte: z.number(),
  ignite_chg_24h_lt: z.number(),
  ignite_score_gte: Score,
  stealth_score_gte: Score,
  stealth_chg_24h_gte: z.number(),
  stealth_chg_24h_lt: z.number(),
  washout_max_3d_30d_gte: z.number(),
  washout_dd_7d_lte: z.number(),
  washout_chg_24h_lt: z.number(),
});

export const StageMetaSchema = z.object({
  code: StageCodeSchema,
  label: z.string(),
  description: z.string(),
  action_hint: z.string(),
});
export type StageMeta = z.infer<typeof StageMetaSchema>;

export const PrefilterRulesSchema = z.object({
  min_vol_24h_usd: NonNegNumber,
  abs_chg_24h_gte_pct: NonNegNumber,
  funding_lte_pct: z.number(),
  include_no_spot: z.boolean(),
  top_vol_rank: NonNegInt,
  deep_scan_limit: NonNegInt,
});

export const DualTagSchema = z.object({
  prio: CrossPrioSchema,
  tag: z.string(),
  description: z.string(),
});

export const DualRulesSchema = z.object({
  strong_stages: z.array(StageCodeSchema),
  neg_funding_lte_pct: z.number(),
  funding_diff_gte_pct: NonNegNumber,
  tags: z.array(DualTagSchema).length(4),
  /** squeeze-1.2 新增：两所价差超过它就不配对；null 只为读旧快照。 */
  max_price_diff_pct: PositiveNumber.nullable().default(null),
});

export const SignalRulesSchema = z.object({
  cooldown_h: NonNegNumber,
  max_rows: PositiveInt,
  windows_h: z.array(z.int()).min(1),
  settle_delay_min: NonNegInt,
  min_kline_coverage_pct: z.number().min(0).max(100),
  stats_days: PositiveInt,
  /* 以下三项 squeeze-1.1 新增；默认值等于旧行为，只为读旧快照。 */
  /** true：停留在同一阶段时过了冷却期会再记一条；false：只在进入阶段时记。 */
  repeat_in_stage: z.boolean().default(true),
  /** 阶段中断不超过这么多分钟仍算连续停留。 */
  stage_gap_min: NonNegInt.default(0),
  /** 阶段事后表现的统计周期，天。 */
  perf_periods_d: z.array(PositiveInt).default([]),
});

export const SqueezeRulesSchema = z.object({
  rule_version: z.string(),
  score_cap: Score,
  list_min_score: Score,
  factors: FactorRulesSchema,
  stage_thresholds: StageThresholdsSchema,
  stages: z.array(StageMetaSchema).length(5),
  prefilter: PrefilterRulesSchema,
  dual: DualRulesSchema,
  signals: SignalRulesSchema,
});
export type SqueezeRules = z.infer<typeof SqueezeRulesSchema>;

import { z } from "zod";

import {
  CrossPrioSchema,
  EpochMs,
  ExchangeSchema,
  NonEmptyString,
  NonNegInt,
  NonNegNumber,
  PositiveInt,
  PositiveNumber,
  Score,
  StageCodeSchema,
} from "./primitives.ts";
import { SqueezeRulesSchema } from "./rules.ts";

/** 单位约定：*_pct 是百分数（1.5 = 1.5%），*_m 是百万美元，funding_pct 是单期费率百分数。 */

export const ExchangeCountsSchema = z.object({
  binance: NonNegInt,
  okx: NonNegInt,
});

export const RunInfoSchema = z.object({
  id: NonEmptyString,
  started_ms: EpochMs,
  finished_ms: EpochMs,
  duration_ms: NonNegInt,
  rule_version: z.string(),
  universe: ExchangeCountsSchema,
  deep_scanned: ExchangeCountsSchema,
  errors: z.array(z.string()),
});
export type RunInfo = z.infer<typeof RunInfoSchema>;

export const FACTOR_KEYS = ["f1", "f2", "f3", "f4", "f5", "f6"] as const;
export type FactorKey = (typeof FACTOR_KEYS)[number];

export const FactorScoresSchema = z.object({
  f1: NonNegInt,
  f2: NonNegInt,
  f3: NonNegInt,
  f4: NonNegInt,
  f5: NonNegInt,
  f6: NonNegInt,
});
export type FactorScores = z.infer<typeof FactorScoresSchema>;

export const SqueezeCandidateSchema = z.object({
  exchange: ExchangeSchema,
  sym: NonEmptyString,
  inst_id: NonEmptyString,
  price: PositiveNumber,
  chg_4h_pct: z.number().nullable(),
  chg_24h_pct: z.number(),
  vol_24h_m: NonNegNumber,
  oi_m: NonNegNumber.nullable(),
  oi_vol_ratio: NonNegNumber.nullable(),
  doi_24h_pct: z.number().nullable(),
  doi_48h_pct: z.number().nullable(),
  has_spot: z.boolean(),
  fr_int_h: PositiveInt.nullable(),
  funding_pct: z.number().nullable(),
  basis_pct: z.number().nullable(),
  top_ls: NonNegNumber.nullable(),
  glb_ls: NonNegNumber.nullable(),
  ls_div: NonNegNumber.nullable(),
  taker_bs: NonNegNumber.nullable(),
  dd_7d_pct: z.number().nullable(),
  max_3d_30d_pct: z.number().nullable(),
  squeeze_score: Score,
  factor_scores: FactorScoresSchema,
  stage_code: StageCodeSchema,
  stage_label: z.string(),
  triggers: z.array(z.string()),
  action_hint: z.string(),
  rule_version: z.string(),
  updated_ms: EpochMs,
  is_dual: z.boolean(),
  cross_tag: z.string().nullable(),
  cross_prio: CrossPrioSchema.nullable(),
  peer_score: Score.nullable(),
  peer_stage: StageCodeSchema.nullable(),
  trade_url: NonEmptyString,
});
export type SqueezeCandidate = z.infer<typeof SqueezeCandidateSchema>;

export const CandidateBriefSchema = z.object({
  inst_id: NonEmptyString,
  price: PositiveNumber,
  chg_24h_pct: z.number(),
  vol_24h_m: NonNegNumber,
  oi_m: NonNegNumber.nullable(),
  funding_pct: z.number().nullable(),
  squeeze_score: Score,
  stage_code: StageCodeSchema,
  stage_label: z.string(),
  trade_url: NonEmptyString,
});
export type CandidateBrief = z.infer<typeof CandidateBriefSchema>;

export const DualRowSchema = z.object({
  sym: NonEmptyString,
  cross_tag: z.string(),
  cross_prio: CrossPrioSchema,
  binance: CandidateBriefSchema,
  okx: CandidateBriefSchema,
  funding_diff_pct: z.number().nullable(),
});
export type DualRow = z.infer<typeof DualRowSchema>;

export const OutcomeSchema = z.object({
  ret_pct: z.number(),
  mfe_pct: z.number(),
  mae_pct: z.number(),
  filled_ms: EpochMs,
});
export type Outcome = z.infer<typeof OutcomeSchema>;

export const OUTCOME_WINDOWS = ["4h", "24h", "48h", "72h"] as const;
export type OutcomeWindow = (typeof OUTCOME_WINDOWS)[number];

/** null 表示「待回填」。 */
export const SignalOutcomesSchema = z.object({
  "4h": OutcomeSchema.nullable(),
  "24h": OutcomeSchema.nullable(),
  "48h": OutcomeSchema.nullable(),
  "72h": OutcomeSchema.nullable(),
});

export const SignalRowSchema = z.object({
  id: NonEmptyString,
  exchange: ExchangeSchema,
  sym: NonEmptyString,
  stage_code: StageCodeSchema,
  score: Score,
  price: PositiveNumber,
  triggered_ms: EpochMs,
  outcomes: SignalOutcomesSchema,
});
export type SignalRow = z.infer<typeof SignalRowSchema>;

export const StageStatSchema = z.object({
  stage_code: StageCodeSchema,
  count: NonNegInt,
  win_rate_24h_pct: z.number().min(0).max(100).nullable(),
  avg_ret_24h_pct: z.number().nullable(),
  avg_mfe_24h_pct: z.number().nullable(),
  avg_mae_24h_pct: z.number().nullable(),
  sample_24h: NonNegInt,
});
export type StageStat = z.infer<typeof StageStatSchema>;

export const SqueezeBlockSchema = z.object({
  run: RunInfoSchema,
  rules: SqueezeRulesSchema,
  candidates: z.array(SqueezeCandidateSchema),
  dual: z.array(DualRowSchema),
  signals: z.array(SignalRowSchema),
  stage_stats: z.array(StageStatSchema),
});
export type SqueezeBlock = z.infer<typeof SqueezeBlockSchema>;

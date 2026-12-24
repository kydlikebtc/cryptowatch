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
import { WindowStatsSchema } from "./sentinelStats.ts";

/**
 * squeeze 块（`squeeze-1.1`）。单位约定：*_pct 是百分数（1.5 = 1.5%），*_m 是百万美元，funding_pct 是单期费率百分数。
 * 1.1 新增的键都带默认值，1.0 的快照仍能解析：空数组 / null 表示「旧快照不知道」。
 */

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

/** 页面认识的触发项代码，顺序同契约包的 HitCode。 */
export const HIT_CODES = [
  "f1.no_spot",
  "f1.interval",
  "f2.ratio",
  "f3.doi",
  "f4.funding",
  "f4.basis",
  "f5.ls_div",
  "f5.glb_ls",
  "f6.max_3d",
  "f6.dd_7d",
] as const;
export type HitCode = (typeof HIT_CODES)[number];

/** 一个命中的触发项。代码不限于 HIT_CODES：规则先于页面升级时，不认识的代码不该让整块报错。 */
export const TriggerHitSchema = z.object({
  code: NonEmptyString,
  score: PositiveInt,
  /** 判定用的数值，单位随代码；没有数值含义时为 null。 */
  value: z.number().nullable(),
});
export type TriggerHit = z.infer<typeof TriggerHitSchema>;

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
  /** 命中的触发项（结构化，与 triggers 同源）；旧快照为空。 */
  trigger_hits: z.array(TriggerHitSchema).default([]),
  /** 进入当前阶段的时刻；旧快照或没有记录为 null。 */
  stage_entered_ms: EpochMs.nullable().default(null),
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

/** null 表示还没到期、待回填，或已放弃回填（放弃的窗口列在 SignalRow.given_up_h）。 */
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
  /** 触发前所处的阶段；首次见到该合约或旧快照为 null。 */
  prev_stage_code: StageCodeSchema.nullable().default(null),
  /** 已放弃回填的窗口（小时）：对应的归因为 null，但不是「待回填」。 */
  given_up_h: z.array(PositiveInt).default([]),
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

/** 某阶段在一个周期里的事后表现（做多视角，没有同期基准，edge_pct 恒为 null）。 */
export const StagePerfSchema = z.object({
  stage_code: StageCodeSchema,
  period_d: PositiveInt,
  rule_version: NonEmptyString,
  /** 信号总数，含还没到期、没回填上的。 */
  n: PositiveInt,
  /** 样本不足 30 的窗口只有样本数。 */
  by_window: z.array(WindowStatsSchema).min(1),
});
export type StagePerf = z.infer<typeof StagePerfSchema>;

export const SqueezeBlockSchema = z.object({
  run: RunInfoSchema,
  rules: SqueezeRulesSchema,
  candidates: z.array(SqueezeCandidateSchema),
  dual: z.array(DualRowSchema),
  signals: z.array(SignalRowSchema),
  stage_stats: z.array(StageStatSchema),
  /** 阶段 × 周期 × 规则版本；旧快照为空。 */
  stage_perf: z.array(StagePerfSchema).default([]),
});
export type SqueezeBlock = z.infer<typeof SqueezeBlockSchema>;

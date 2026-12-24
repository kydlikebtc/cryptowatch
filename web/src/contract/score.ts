import { z } from "zod";

import { EpochMs, NonEmptyString, NonNegInt, PositiveInt } from "./primitives.ts";

/**
 * score 块（`score-1.0`，cadence 3600s）：综合评分。与 packages/contract 的 score.py 一一对应。
 *
 * 展示纪律：score 为 null 时显示「数据不足」，绝不显示 0；disclosure.notes 的每一句都必须原样显示。
 */

export const SCORE_BANDS = ["strong_bear", "bear", "neutral", "bull", "strong_bull"] as const;
export const ScoreBandSchema = z.enum(SCORE_BANDS);
export type ScoreBand = z.infer<typeof ScoreBandSchema>;

/** experimental 实验评分；calibrated 回测定权且核对过留出集。 */
export const ScoreStatusSchema = z.enum(["experimental", "calibrated"]);
export type ScoreStatus = z.infer<typeof ScoreStatusSchema>;

/** 资金流 / 持仓与杠杆 / 期权 / 波动与量能 / 结构 / 外部。 */
export const FACTOR_FAMILIES = ["F", "P", "O", "V", "S", "E"] as const;
export type FactorFamily = (typeof FACTOR_FAMILIES)[number];

/** 核心层 / 卫星层 / 只观察不计分。 */
export const FACTOR_LAYERS = ["core", "satellite", "watch"] as const;
export type FactorLayer = (typeof FACTOR_LAYERS)[number];

/** 取不到值的原因。 */
export const FACTOR_REASONS = [
  "no_data",
  "low_coverage",
  "stale_input",
  "short_baseline",
  "zero_dispersion",
  "disabled",
  "not_connected",
] as const;
export type FactorReason = (typeof FACTOR_REASONS)[number];

export const MAX_SCORE_HISTORY = 180;
export const MAX_TOP_FACTORS = 5;

/** −100…100 的整数，正为偏多。 */
const SignedScore = z.int().min(-100).max(100);
/** 0–1 的占比。 */
const Share = z.number().min(0).max(1);

export const TopFactorSchema = z.object({
  factor_id: NonEmptyString,
  label: NonEmptyString,
  /** 得分，范围 ±该因子的权重。 */
  points: z.number(),
});
export type TopFactor = z.infer<typeof TopFactorSchema>;

export const ScoreConflictSchema = z.object({
  active: z.boolean(),
  /** active=false 时为 null。 */
  reason: z.string().nullable(),
});
export type ScoreConflict = z.infer<typeof ScoreConflictSchema>;

export const TrainedSpanSchema = z.object({
  from_ms: EpochMs,
  to_ms: EpochMs,
  run_id: NonEmptyString,
});
export type TrainedSpan = z.infer<typeof TrainedSpanSchema>;

/** 一个评分版本在正式格上的结果；线上与影子版本同一结构。 */
export const ScoreViewSchema = z.object({
  scorer_version: NonEmptyString,
  config_hash: z.string().regex(/^[0-9a-f]{12}$/),
  status: ScoreStatusSchema,
  score: SignedScore.nullable(),
  band: ScoreBandSchema.nullable(),
  band_label: NonEmptyString,
  /** 有数据的因子权重 ÷ 100。 */
  coverage: Share,
  core_coverage: Share,
  n_used: NonNegInt,
  n_total: NonNegInt,
  /** 按 |points| 降序。 */
  top: z.array(TopFactorSchema).max(MAX_TOP_FACTORS),
  conflict: ScoreConflictSchema,
  /** 先验等权版为 null。 */
  trained: TrainedSpanSchema.nullable(),
});
export type ScoreView = z.infer<typeof ScoreViewSchema>;

/** 非正式整点的预览读数，不进任何统计。 */
export const ScorePreviewSchema = z.object({
  as_of_ms: EpochMs,
  score: SignedScore.nullable(),
  band: ScoreBandSchema.nullable(),
  coverage: Share,
});
export type ScorePreview = z.infer<typeof ScorePreviewSchema>;

/** 历史曲线上的一点；分数为 null 的格不下发，曲线留缺口。 */
export const ScorePointSchema = z.object({
  ts_ms: EpochMs,
  score: SignedScore,
  band: ScoreBandSchema,
});
export type ScorePoint = z.infer<typeof ScorePointSchema>;

export const ScoreRangeSchema = z.object({
  min: SignedScore,
  max: SignedScore,
  p10: z.number(),
  p90: z.number(),
});
export type ScoreRange = z.infer<typeof ScoreRangeSchema>;

export const FactorRowSchema = z.object({
  id: NonEmptyString,
  family: z.enum(FACTOR_FAMILIES),
  label: NonEmptyString,
  layer: z.enum(FACTOR_LAYERS),
  /** A 可回补 ≥ 2 年；B 30–240 天或代理口径；C 只能从记录之日起积累。 */
  history_class: z.enum(["A", "B", "C"]),
  /** proxy = 历史口径与线上不同。 */
  parity: z.enum(["same", "proxy"]),
  raw: z.number().nullable(),
  raw_unit: NonEmptyString,
  /** 标准化到 [-1, 1]。 */
  norm: z.number().min(-1).max(1).nullable(),
  /** 类别取值；数值因子为 null。 */
  cat: z.string().nullable(),
  coverage: Share.nullable(),
  /** 缺 raw 或 norm（类别因子缺 cat）时必有；short_baseline 显示「积累中」。 */
  reason: z.enum(FACTOR_REASONS).nullable(),
  as_of_ms: EpochMs.nullable(),
  /** 0 表示只观察不计分。 */
  weight: z.int().min(0).max(100),
  sign: z.literal([1, -1, 0]),
  /** 不计分、缺数据或数据许可未清时为 null，不是 0。 */
  points: z.number().nullable(),
  baseline_n: NonNegInt,
  /** 基线里来自长历史回灌的占比。 */
  seed_share: Share,
});
export type FactorRow = z.infer<typeof FactorRowSchema>;

export const DisclosureSchema = z.object({
  /** 权重所依据的样本；先验等权版为 null。 */
  sample: z.object({ span_days: NonNegInt, n_bars: NonNegInt, n_eff: NonNegInt }).nullable(),
  /** 留出集上的秩相关；没有为 null。 */
  ic: z
    .object({
      window_h: PositiveInt,
      value: z.number().min(-1).max(1),
      t_adj: z.number(),
      n_eff: NonNegInt,
    })
    .nullable(),
  hypotheses_tested: NonNegInt.nullable(),
  holdout_checked: z.boolean(),
  live_since_ms: EpochMs,
  live_days: NonNegInt,
  /** 固定披露句，逐句原样显示。 */
  notes: z.array(NonEmptyString).min(1),
});
export type Disclosure = z.infer<typeof DisclosureSchema>;

export const ScoreBlockSchema = z.object({
  symbol: NonEmptyString,
  /** live / shadow / factors 对应的正式格时刻。 */
  as_of_ms: EpochMs,
  factor_set_version: NonEmptyString,
  live: ScoreViewSchema,
  shadow: ScoreViewSchema.nullable(),
  /** 最近整点正好是正式格、或那个整点的面板还没算好时为 null。 */
  preview: ScorePreviewSchema.nullable(),
  /** 近 30 日正式值，按 ts_ms 升序。 */
  history: z.array(ScorePointSchema).max(MAX_SCORE_HISTORY),
  range_30d: ScoreRangeSchema.nullable(),
  /** 因子集全部因子，顺序同规则文件。 */
  factors: z.array(FactorRowSchema),
  disclosure: DisclosureSchema,
});
export type ScoreBlock = z.infer<typeof ScoreBlockSchema>;

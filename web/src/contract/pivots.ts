import { z } from "zod";

import {
  EpochMs,
  NonEmptyString,
  NonNegInt,
  NonNegNumber,
  Pct100,
  PositiveNumber,
  Score,
} from "./primitives.ts";
import { SampleTagSchema } from "./sentinelStats.ts";

/**
 * pivots 块（`pivots-1.1`，cadence 900s）：小 / 中 / 大三级已确认拐点与疑似拐点。
 * 与 packages/contract 的 pivots.py 一一对应；1.1 新增的键都带默认值，1.0 的 payload 仍能解析。
 */

export const PIVOT_LEVELS = ["small", "mid", "large"] as const;
export type PivotLevelName = (typeof PIVOT_LEVELS)[number];

export const PIVOT_TIMEFRAMES = ["4h", "1d", "1w"] as const;
export type PivotTimeframe = (typeof PIVOT_TIMEFRAMES)[number];

export const PivotKindSchema = z.enum(["high", "low"]);
export type PivotKind = z.infer<typeof PivotKindSchema>;

/** 一个已确认拐点；第一个拐点没有「上一段」，swing_* 为 null。 */
export const PivotPointSchema = z.object({
  kind: PivotKindSchema,
  price: PositiveNumber,
  /** 极值所在 K 线的开盘时刻。 */
  extreme_ms: EpochMs,
  /** 触发确认的那根 K 线的收盘时刻。 */
  confirmed_ms: EpochMs,
  swing_pct: z.number().nullable(),
  swing_atr: NonNegNumber.nullable(),
});
export type PivotPoint = z.infer<typeof PivotPointSchema>;

/** 当前未确认的极值（候选拐点）。 */
export const PendingPivotSchema = z.object({
  kind: PivotKindSchema,
  price: PositiveNumber,
  ms: EpochMs,
  /** 最近收盘价自该极值的回撤 ÷ ATR14。 */
  retrace_atr: NonNegNumber,
  /** 确认所需的回撤倍数。 */
  need_atr: PositiveNumber,
});
export type PendingPivot = z.infer<typeof PendingPivotSchema>;

export const PivotLevelSchema = z.object({
  level: z.enum(PIVOT_LEVELS),
  timeframe: z.enum(PIVOT_TIMEFRAMES),
  /** 波动单位 = 该周期当前 ATR14，美元；K 线不足为 null。 */
  unit_usd: PositiveNumber.nullable(),
  n: PositiveNumber,
  /** 最近 5 个已确认拐点，按 confirmed_ms 升序（最后一个最新）。 */
  confirmed: z.array(PivotPointSchema),
  pending: PendingPivotSchema.nullable(),
});
export type PivotLevel = z.infer<typeof PivotLevelSchema>;

/** 四个并行模型的固定顺序：量价衰竭 / CVD 背离 / 杠杆出清 / 拥挤极值。 */
export const SUSPECT_MODEL_IDS = ["M1", "M2", "M3", "M4"] as const;

export const SuspectFeatureSchema = z.object({
  /** 条件编号，如 "X2"。 */
  id: NonEmptyString,
  label: NonEmptyString,
  /** null = 数据不可用，不是未命中。 */
  hit: z.boolean().nullable(),
  value: z.number().nullable(),
});
export type SuspectFeature = z.infer<typeof SuspectFeatureSchema>;

export const SuspectModelSchema = z.object({
  id: NonEmptyString,
  label: NonEmptyString,
  /** 当前评估见顶还是见底；门槛不成立为 null。 */
  kind: PivotKindSchema.nullable(),
  score: Score,
  threshold: Score,
  fired: z.boolean(),
  features: z.array(SuspectFeatureSchema),
  /** 历史统计：过去 n 次触发里命中的占比；必须与 n、区间一起显示。 */
  precision_pct: Pct100.nullable(),
  n: NonNegInt,
  ci_low_pct: Pct100.nullable(),
  ci_high_pct: Pct100.nullable(),
  /** 精度 ÷ 样本行基准率。 */
  lift: NonNegNumber.nullable(),
  sample_tag: SampleTagSchema,
  /** true = 样本外不足 30 次，这里是样本内数字。 */
  in_sample: z.boolean(),
});
export type SuspectModel = z.infer<typeof SuspectModelSchema>;

export const ComboHitSchema = z.object({
  combo_id: NonEmptyString,
  label: NonEmptyString,
  kind: PivotKindSchema,
});
export type ComboHit = z.infer<typeof ComboHitSchema>;

/** 组合库摘要（每周一重估）。 */
export const SuspectCombosSchema = z.object({
  active: NonNegInt,
  total: NonNegInt,
  rows_total: NonNegInt,
  rows_done: NonNegInt,
  reestimated_ms: EpochMs.nullable(),
  next_ms: EpochMs.nullable(),
  active_hits: z.array(ComboHitSchema).max(5),
});
export type SuspectCombos = z.infer<typeof SuspectCombosSchema>;

/** 疑似拐点。available=false 时只有 reason 有意义；总览写「x / 4 个模型触发」，不合成总概率。 */
export const SuspectedSchema = z.object({
  available: z.boolean(),
  reason: z.string().nullable(),
  as_of_ms: EpochMs.nullable().default(null),
  rule_version: z.string().nullable().default(null),
  /** 全部 4H K 线里的命中率。 */
  base_rate_all_pct: Pct100.nullable().default(null),
  /** 样本行（已创新高 / 新低）里的命中率；提升倍数对照它。 */
  base_rate_rows_pct: Pct100.nullable().default(null),
  fired_high: NonNegInt.default(0),
  fired_low: NonNegInt.default(0),
  /** 可用时固定 4 个；不可用时为空。 */
  models: z.array(SuspectModelSchema).default([]),
  combos: SuspectCombosSchema.nullable().default(null),
});
export type Suspected = z.infer<typeof SuspectedSchema>;

export const PivotsBlockSchema = z.object({
  levels: z.array(PivotLevelSchema),
  suspected: SuspectedSchema,
  rule_version: NonEmptyString,
});
export type PivotsBlock = z.infer<typeof PivotsBlockSchema>;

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
 * pivots 块（`pivots-1.2`，cadence 900s）：小 / 中 / 大三级已确认拐点与疑似拐点。
 * 与 packages/contract 的 pivots.py 一一对应；1.1（疑似拐点）与 1.2（`PivotPoint.context`）新增的键
 * 都带默认值，旧版的 payload 仍能解析。
 */

export const PIVOT_LEVELS = ["small", "mid", "large"] as const;
export type PivotLevelName = (typeof PIVOT_LEVELS)[number];

export const PIVOT_TIMEFRAMES = ["4h", "1d", "1w"] as const;
export type PivotTimeframe = (typeof PIVOT_TIMEFRAMES)[number];

export const PivotKindSchema = z.enum(["high", "low"]);
export type PivotKind = z.infer<typeof PivotKindSchema>;

/** 拐点确认那一刻的盘面，窗口是「极值那根开盘 → 确认那根收盘」；写下后不再改。缺哪项哪项为 null。 */
export const PivotContextSchema = z
  .object({
    /** 确认那根的成交量 ÷ 它之前 30 根同周期均量。 */
    vol_x: NonNegNumber.nullable(),
    /** 窗口内币安永续、现货的主动净买入，币数量。 */
    perp_net_btc: z.number().nullable(),
    spot_net_btc: z.number().nullable(),
    /** 窗口两端持仓量的变化，百分数，两端是同一组场所。 */
    oi_chg_pct: z.number().nullable(),
    /** 窗口内多头、空头强平额，百万美元；两项同时有值或同时为 null。 */
    liq_long_usd_m: NonNegNumber.nullable(),
    liq_short_usd_m: NonNegNumber.nullable(),
    /** 确认时刻资金费率在近 30 日里的分位。 */
    funding_pctile: Pct100.nullable(),
  })
  .refine((v) => Object.values(v).some((value) => value !== null), "context 的七项不能全为 null")
  .refine(
    (v) => (v.liq_long_usd_m === null) === (v.liq_short_usd_m === null),
    "两个强平额必须同时为 null 或同时有值",
  );
export type PivotContext = z.infer<typeof PivotContextSchema>;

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
  /** 确认那一刻的盘面；没有特征的旧拐点、旧快照为 null。 */
  context: PivotContextSchema.nullable().default(null),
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

import { z } from "zod";

import {
  EpochMs,
  NonEmptyString,
  NonNegNumber,
  PositiveNumber,
} from "./primitives.ts";

/**
 * pivots 块（`pivots-1.0`，cadence 900s）：小 / 中 / 大三级已确认拐点。
 * 与 packages/contract 的 pivots.py 一一对应。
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

/** 疑似拐点模型的占位：本期恒为不可用，reason 给出期次。 */
export const SuspectedSchema = z.object({
  available: z.boolean(),
  reason: z.string().nullable(),
});
export type Suspected = z.infer<typeof SuspectedSchema>;

export const PivotsBlockSchema = z.object({
  levels: z.array(PivotLevelSchema),
  suspected: SuspectedSchema,
  rule_version: NonEmptyString,
});
export type PivotsBlock = z.infer<typeof PivotsBlockSchema>;

import { z } from "zod";

import { NonEmptyString, NonNegInt, NonNegNumber, PositiveInt } from "./primitives.ts";
import { Dir3Schema } from "./range.ts";
import { SeveritySchema } from "./sentinels.ts";

/**
 * sentinel_stats 块（`sentinel_stats-1.0`，cadence 900s）：哨兵事后表现。
 * 与 packages/contract 的 sentinel_stats.py 一一对应。
 *
 * 展示纪律：样本不足（insufficient）时统计字段全为 null，只显示样本数，绝不显示 0；
 * 线上（live）与回放（replay）分开显示，不合并。
 */

/** 样本分级：< 30 样本不足 / 30–99 低置信 / ≥ 100 正常。 */
export const SAMPLE_TAGS = ["insufficient", "low_confidence", "ok"] as const;
export const SampleTagSchema = z.enum(SAMPLE_TAGS);
export type SampleTag = z.infer<typeof SampleTagSchema>;

export const STATS_SOURCES = ["live", "replay"] as const;
export type StatsSource = (typeof STATS_SOURCES)[number];

export const STATS_PERIODS = ["30d", "all"] as const;
export type StatsPeriod = (typeof STATS_PERIODS)[number];

export const MAX_STATS_ROWS = 400;

/** 0–100 的百分数。 */
export const Pct100 = z.number().min(0).max(100);

/** 一行统计在一个窗口上的数字；收益都是顺着事件方向的口径，百分数。 */
export const WindowStatsSchema = z.object({
  window_h: PositiveInt,
  /** 已回填的事件数。 */
  filled: NonNegInt,
  /** 互不重叠的事件数；胜率区间按它算。 */
  n_eff: NonNegInt.nullable(),
  sample_tag: SampleTagSchema,
  /** 顺向收益 > 0 的占比；无方向事件为 null。 */
  win_rate_pct: Pct100.nullable(),
  ci_low_pct: Pct100.nullable(),
  ci_high_pct: Pct100.nullable(),
  avg_ret_pct: z.number().nullable(),
  med_ret_pct: z.number().nullable(),
  avg_mfe_pct: z.number().nullable(),
  avg_mae_pct: z.number().nullable(),
  avg_abs_ret_pct: NonNegNumber.nullable(),
  /** 平均顺向收益 − 方向 × 同期无条件基准的平均收益。 */
  edge_pct: z.number().nullable(),
  /** 与前一次触发间隔小于窗口的占比。 */
  cluster_share_pct: Pct100.nullable(),
});
export type WindowStats = z.infer<typeof WindowStatsSchema>;

export const StatsRowSchema = z.object({
  rule_id: NonEmptyString,
  rule_version: NonEmptyString,
  dir: Dir3Schema,
  severity: SeveritySchema,
  source: z.enum(STATS_SOURCES),
  period: z.enum(STATS_PERIODS),
  /** 事件总数，含还没到期、没回填上的。 */
  n: PositiveInt,
  /** 顺序同块上的 windows_h。 */
  by_window: z.array(WindowStatsSchema),
});
export type StatsRow = z.infer<typeof StatsRowSchema>;

/** 无条件基准：同期全部正式格的同窗口表现。 */
export const BaselineRowSchema = z.object({
  period: z.enum(STATS_PERIODS),
  window_h: PositiveInt,
  n: NonNegInt,
  up_share_pct: Pct100.nullable(),
  avg_ret_pct: z.number().nullable(),
  avg_abs_ret_pct: NonNegNumber.nullable(),
});
export type BaselineRow = z.infer<typeof BaselineRowSchema>;

export const SentinelStatsBlockSchema = z.object({
  rule_version: NonEmptyString,
  windows_h: z.array(PositiveInt).min(1),
  baseline: z.array(BaselineRowSchema),
  rows: z.array(StatsRowSchema).max(MAX_STATS_ROWS),
});
export type SentinelStatsBlock = z.infer<typeof SentinelStatsBlockSchema>;

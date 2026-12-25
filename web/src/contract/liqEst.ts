import { z } from "zod";

import { CexVenueSchema, PositionSideSchema, UnavailableItemSchema } from "./chainBase.ts";
import {
  EpochMs,
  NonEmptyString,
  NonNegInt,
  NonNegNumber,
  Pct100,
  PositiveInt,
  PositiveNumber,
  followsOrder,
} from "./primitives.ts";

/**
 * liq_est 块（`liq_est-1.1`，cadence 300s）：清算估算带。**模型估算，不是真实持仓。**
 * 与 packages/contract 的 liq_est.py 一一对应。1.1 加了校准的积累进度，带默认值。
 *
 * 强度（rel）只在同一张图内可比。`calibration.status` 不是 calibrated 时 amount_m 与 model_usd_m
 * 恒为 null，页面不许自行折算美元。数据不足时 venues_used 为空、两档的 bands / bins 为空数组。
 */

export const LIQ_PROFILE_IDS = ["short", "major"] as const;
export const LiqProfileIdSchema = z.enum(LIQ_PROFILE_IDS);
export type LiqProfileId = z.infer<typeof LiqProfileIdSchema>;

export const CALIBRATION_STATUSES = ["uncalibrated", "calibrated", "stale"] as const;
export type CalibrationStatus = (typeof CALIBRATION_STATUSES)[number];

export const MAX_BANDS_PER_SIDE = 5;

/** 还没通过校准的原因，按这个顺序列出。 */
export const CALIBRATION_GAPS = ["days", "volatile_days", "lift", "spearman", "params", "no_data"] as const;
export const CalibrationGapSchema = z.enum(CALIBRATION_GAPS);
export type CalibrationGap = z.infer<typeof CalibrationGapSchema>;

/** 校准的积累进度。 */
export const CalibrationProgressSchema = z.object({
  /** 按实际观测到的时间折算的天数，不是首末两点的跨度。 */
  days: NonNegNumber,
  days_need: PositiveInt,
  volatile_days: NonNegInt,
  volatile_days_need: NonNegInt,
  last_try_ms: EpochMs.nullable(),
  blocked_by: z
    .array(CalibrationGapSchema)
    .refine((v) => followsOrder(v, CALIBRATION_GAPS), "blocked_by 必须按固定顺序、不重复"),
});
export type CalibrationProgress = z.infer<typeof CalibrationProgressSchema>;

export const LiqCalibrationSchema = z
  .object({
    /** stale：曾经达标但规则已变或结果过旧，按未校准对待。 */
    status: z.enum(CALIBRATION_STATUSES),
    as_of_ms: EpochMs.nullable(),
    /** 样本外带级命中提升倍数。 */
    lift: NonNegNumber.nullable(),
    spearman: z.number().min(-1).max(1).nullable(),
    /** 参与校准的实际强平数据天数。 */
    days: NonNegInt.nullable(),
    /** 积累进度；旧快照为 null。 */
    progress: CalibrationProgressSchema.nullable().default(null),
  })
  .refine((v) => v.status !== "calibrated" || v.progress === null || v.progress.blocked_by.length === 0, {
    error: "status=calibrated 时 blocked_by 必须为空",
    path: ["progress", "blocked_by"],
  });
export type LiqCalibration = z.infer<typeof LiqCalibrationSchema>;

export const LiqBandSchema = z.object({
  px_lo: PositiveNumber,
  px_hi: PositiveNumber,
  /** 哪一侧的强平：long 在现价下方，short 在上方。 */
  side: PositionSideSchema,
  rel: Pct100,
  strength: z.enum(["high", "med"]),
  amount_m: NonNegNumber.nullable(),
  /** 两档参数在同一价位都很强。 */
  resonance: z.boolean(),
});
export type LiqBand = z.infer<typeof LiqBandSchema>;

export const LiqEstBinSchema = z.object({
  /** $250 价位桶下沿。 */
  px: PositiveNumber,
  long_rel: Pct100,
  short_rel: Pct100,
});
export type LiqEstBin = z.infer<typeof LiqEstBinSchema>;

export const LiqProfileSchema = z.object({
  id: LiqProfileIdSchema,
  window_h: PositiveNumber,
  half_life_h: PositiveNumber,
  /** 假设的杠杆分布，权重合计为 1。 */
  leverage: z.array(z.object({ lev: z.number().gt(1), w: z.number().min(0).max(1) })).min(1),
  mmr: z.array(z.object({ venue: CexVenueSchema, mmr: z.number().gt(0).lt(1) })),
  /** 每侧至多 5 条，按 px_lo 降序。 */
  bands: z.array(LiqBandSchema).max(2 * MAX_BANDS_PER_SIDE),
  /** 按 px 升序。 */
  bins: z.array(LiqEstBinSchema),
});
export type LiqProfile = z.infer<typeof LiqProfileSchema>;

/**
 * 一条被价格扫掉的估算带。由相邻价位、前后脚被扫的几档合成，时间与价位不是同一档的：
 * `ts_ms` 是开始扫的那档，`px` 是最重的那档，价格到 `px` 可能要晚几个 5 分钟桶。
 */
export const SweptBandSchema = z.object({
  /** 开始扫的那个 5 分钟桶的结束时刻。 */
  ts_ms: EpochMs,
  /** 最重一档的下沿。 */
  px: PositiveNumber,
  side: PositionSideSchema,
  profile: LiqProfileIdSchema,
  /** 被扫前的相对强度。 */
  rel: Pct100,
  model_usd_m: NonNegNumber.nullable(),
  /** 从开始扫到扫完、前后各加 5 分钟的同侧实际强平额；没有强平数据为 null。 */
  actual_usd_m: NonNegNumber.nullable(),
  /** 实际额含抽样流、或这段时间收得不全，只是下限（显示「≥」）。 */
  actual_lower_bound: z.boolean(),
  /** 扫完的那个 5 分钟桶的结束时刻，一个桶扫完时等于 ts_ms；旧快照没有，为 null。 */
  end_ms: EpochMs.nullable().default(null),
  /** 扫过的价位范围 [px_lo, px_hi)；旧快照没有，为 null。 */
  px_lo: PositiveNumber.nullable().default(null),
  px_hi: PositiveNumber.nullable().default(null),
});
export type SweptBand = z.infer<typeof SweptBandSchema>;

export const LiqEstBlockSchema = z.object({
  symbol: NonEmptyString,
  price: PositiveNumber.nullable(),
  as_of_ms: EpochMs,
  rule_version: NonEmptyString,
  venues_used: z.array(CexVenueSchema),
  /** 模型在场名义额 ÷ 参与场所 OI × 100（自检用）。 */
  model_share_pct: NonNegNumber.nullable(),
  calibration: LiqCalibrationSchema,
  /** 固定两档，顺序同 LIQ_PROFILE_IDS。 */
  profiles: z.array(LiqProfileSchema).length(LIQ_PROFILE_IDS.length),
  /** 近 72 小时被扫的带，最新在前。 */
  swept: z.array(SweptBandSchema),
  unavailable: z.array(UnavailableItemSchema),
  /** 口径说明，卡片必须展示。 */
  disclaimer: NonEmptyString,
});
export type LiqEstBlock = z.infer<typeof LiqEstBlockSchema>;

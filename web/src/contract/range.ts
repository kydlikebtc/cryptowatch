import { z } from "zod";

import {
  EpochMs,
  NonEmptyString,
  NonNegInt,
  NonNegNumber,
  PositiveNumber,
} from "./primitives.ts";

/**
 * range 块（`range-1.1`，cadence 60s）：4H / 1H 动态箱体、破位跟踪、波段 6 阶段。
 * 与 packages/contract 的 range.py 一一对应；1.0 就有的跨字段约束（如 in_range 时 breakout 必为 null）
 * 由发布方保证，页面只校验形状，渲染时对每个可空字段单独兜底。
 * 1.1 加了 `tp1_on_break_bar` 与 `prior_breakout`，都带默认值，1.0 的快照仍能解析；它们的约束页面也校验。
 */

/** 方向：1 向上 / 偏多，-1 向下 / 偏空。 */
export const DirSchema = z.literal([1, -1]);
export type Dir = z.infer<typeof DirSchema>;

/** 带「无方向」的方向。 */
export const Dir3Schema = z.literal([1, -1, 0]);
export type Dir3 = z.infer<typeof Dir3Schema>;

export const DEV_STATES = [
  "above_vah",
  "inside",
  "below_val",
  "outside_high",
  "outside_low",
] as const;
export type DevState = (typeof DEV_STATES)[number];

export const VOL_TAGS = ["thin", "warm", "hot"] as const;
export type VolTag = (typeof VOL_TAGS)[number];

/** 波段 6 阶段，下标 + 1 即 `phase`。 */
export const PHASE_CODES = [
  "forming",
  "mature",
  "breakout",
  "expansion",
  "target",
  "failed",
] as const;
export const PhaseCodeSchema = z.enum(PHASE_CODES);
export type PhaseCode = z.infer<typeof PhaseCodeSchema>;

/** 助推因子的固定集合与顺序。 */
export const BOOSTER_IDS = [
  "F_zperp_24h",
  "F_zperp_7d",
  "F_spot_perp24",
  "O_dvol_pct",
  "V_mkt24h",
  "E_btc_qqq",
] as const;
export type BoosterId = (typeof BOOSTER_IDS)[number];

/** 上一个已结束（被破位）的箱体。 */
export const PrevRangeSchema = z.object({
  start_ms: EpochMs,
  /** 破位那根 K 线的收盘时刻。 */
  end_ms: EpochMs,
  high: PositiveNumber,
  low: PositiveNumber,
  mid: PositiveNumber,
  width_usd: PositiveNumber,
  duration_h: NonNegNumber,
  exit_dir: DirSchema,
});
export type PrevRange = z.infer<typeof PrevRangeSchema>;

/** 历史箱体持续时间分布；n 不足规则下限时 verdict 为 null。 */
export const DurationStatsSchema = z.object({
  n: NonNegInt,
  cur_h: NonNegNumber.nullable(),
  median_h: NonNegNumber.nullable(),
  mean_h: NonNegNumber.nullable(),
  min_h: NonNegNumber.nullable(),
  max_h: NonNegNumber.nullable(),
  vs_med_pct: z.number().nullable(),
  verdict: z.string().nullable(),
});
export type DurationStats = z.infer<typeof DurationStatsSchema>;

/** 一次破位及其后续跟踪。 */
export const BreakoutSchema = z.object({
  dir: DirSchema,
  /** 被越过的破位确认位。 */
  brk_px: PositiveNumber,
  brk_ms: EpochMs,
  tp1: PositiveNumber,
  tp2: PositiveNumber,
  /** 破位那根 K 线成交量 ÷ 同周期 30 日均量；基线不足为 null。 */
  vol_rel: NonNegNumber.nullable(),
  vol_tag: z.enum(VOL_TAGS).nullable(),
  age_h: NonNegNumber,
  in_golden_window: z.boolean(),
  /** 破位后顺向最大延伸 ÷ 箱宽。 */
  ext_w: NonNegNumber,
  tp1_hit: z.boolean(),
  tp2_hit: z.boolean(),
  failed: z.boolean(),
  /** 破位那根 K 线自己就越过了 TP1；旧快照为 null。 */
  tp1_on_break_bar: z.boolean().nullable().default(null),
});
export type Breakout = z.infer<typeof BreakoutSchema>;

/** 仍在跟踪的上一次破位，连同它结束的那个箱体。 */
export const TrackedBreakoutSchema = z
  .object({
    range: PrevRangeSchema,
    breakout: BreakoutSchema,
  })
  .refine((v) => v.range.exit_dir === v.breakout.dir, "range.exit_dir 与 breakout.dir 必须一致")
  .refine((v) => v.breakout.brk_ms === v.range.end_ms, "breakout.brk_ms 必须等于 range.end_ms");
export type TrackedBreakout = z.infer<typeof TrackedBreakoutSchema>;

/** 一个周期的动态箱体。in_range=false 时箱体字段全为 null。 */
export const RangeInfoSchema = z
  .object({
    in_range: z.boolean(),
    start_ms: EpochMs.nullable(),
    age_h: NonNegNumber.nullable(),
    /** 无箱体时：距上一个箱体结束的小时数。 */
    wait_h: NonNegNumber.nullable(),
    width_usd: PositiveNumber.nullable(),
    width_atr: PositiveNumber.nullable(),
    high: PositiveNumber.nullable(),
    low: PositiveNumber.nullable(),
    mid: PositiveNumber.nullable(),
    poc: PositiveNumber.nullable(),
    vah: PositiveNumber.nullable(),
    val: PositiveNumber.nullable(),
    /** 现价在箱内的位置（百分数），可小于 0 或大于 100。 */
    pos_range_pct: z.number().nullable(),
    dev_state: z.enum(DEV_STATES).nullable(),
    prev_range: PrevRangeSchema.nullable(),
    duration_stats: DurationStatsSchema,
    breakout: BreakoutSchema.nullable(),
    /** 新箱体已经成立、但上一次破位仍在跟踪时给出；没有在跟踪、或旧快照为 null。 */
    prior_breakout: TrackedBreakoutSchema.nullable().default(null),
  })
  .refine((v) => v.in_range || v.prior_breakout === null, {
    error: "in_range=false 时 prior_breakout 必须为 null",
    path: ["prior_breakout"],
  });
export type RangeInfo = z.infer<typeof RangeInfoSchema>;

/** 波段当前阶段；等待新箱体时 phase / phase_code 为 null。 */
export const WavePhaseSchema = z.object({
  dir: Dir3Schema,
  phase: z.int().min(1).max(PHASE_CODES.length).nullable(),
  phase_code: PhaseCodeSchema.nullable(),
  phase_label: NonEmptyString,
  tip: z.string(),
});
export type WavePhase = z.infer<typeof WavePhaseSchema>;

export const PhaseDurationSchema = z.object({
  cur_h: NonNegNumber.nullable(),
  median_h: NonNegNumber.nullable(),
  n: NonNegInt,
});
export type PhaseDuration = z.infer<typeof PhaseDurationSchema>;

/** 波段所依据的 4H 箱体的五个价位。 */
export const WaveRangeSchema = z.object({
  lo: PositiveNumber,
  mid: PositiveNumber,
  hi: PositiveNumber,
  brk_up_px: PositiveNumber,
  brk_dn_px: PositiveNumber,
});
export type WaveRange = z.infer<typeof WaveRangeSchema>;

/**
 * 一个助推因子；available=false 时 value 为 null、reading 说明原因。
 * value 的单位随因子不同：z 值 / 分位（0–100）/ 倍数 / 百分点（仅 E_btc_qqq）。
 */
export const BoosterSchema = z.object({
  id: z.enum(BOOSTER_IDS),
  label: NonEmptyString,
  value: z.number().nullable(),
  available: z.boolean(),
  reading: z.string(),
});
export type Booster = z.infer<typeof BoosterSchema>;

/** 波段历程里的一段。 */
export const WaveSegmentSchema = z.object({
  phase_code: PhaseCodeSchema,
  dir: Dir3Schema,
  start_ms: EpochMs,
  end_ms: EpochMs,
  change_pct: z.number(),
  duration_h: NonNegNumber,
});
export type WaveSegment = z.infer<typeof WaveSegmentSchema>;

export const WaveInfoSchema = z.object({
  wave: WavePhaseSchema,
  phase_duration: PhaseDurationSchema,
  range: WaveRangeSchema.nullable(),
  breakout: BreakoutSchema.nullable(),
  boosters: z.array(BoosterSchema),
  /** 最近 30 段已结束的阶段，按 start_ms 升序。 */
  history: z.array(WaveSegmentSchema),
});
export type WaveInfo = z.infer<typeof WaveInfoSchema>;

export const RangeBlockSchema = z.object({
  range_4h: RangeInfoSchema,
  range_1h: RangeInfoSchema,
  wave: WaveInfoSchema,
  rule_version: NonEmptyString,
});
export type RangeBlock = z.infer<typeof RangeBlockSchema>;

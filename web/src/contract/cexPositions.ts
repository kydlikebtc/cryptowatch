import { z } from "zod";

import { CEX_VENUES, CexVenueSchema, Pct100, UnavailableItemSchema } from "./chainBase.ts";
import { EpochMs, NonEmptyString, NonNegInt, NonNegNumber, PositiveInt, PositiveNumber } from "./primitives.ts";

/**
 * cex_positions 块（`cex_positions-1.0`，cadence 300s）：CEX 估算层，全部由公开聚合数据推算，
 * 不是逐户实测。与 packages/contract 的 cex_positions.py 一一对应。
 *
 * 行数固定：被配置剔除的场所保留原有的行（数值全为 null），原因在 `unavailable` 里
 * （`venue_disabled:<venue>`）。批次规模是下限，文案写「不少于」。
 */

export const RATIO_KINDS = ["top_position", "top_account", "all_account"] as const;
export type RatioKind = (typeof RATIO_KINDS)[number];

export const TILT_LABELS = ["aligned_long", "aligned_short", "split", "neutral"] as const;
export type TiltLabel = (typeof TILT_LABELS)[number];

export const BATCH_SIDES = ["long", "short", "unknown"] as const;
export type BatchSide = (typeof BATCH_SIDES)[number];

/** 批次状态，顺序即服务端的判定优先级。 */
export const BATCH_STATUSES = [
  "cleared",
  "expired",
  "unlabeled",
  "stopping_out",
  "underwater_holding",
  "underwater_reducing",
  "taking_profit",
  "in_profit_holding",
  "in_profit_reduced",
  "back_to_cost",
  "fresh",
  "contested",
] as const;
export type BatchStatus = (typeof BATCH_STATUSES)[number];

/** 倾向表固定 7 行：binance × 3、okx × 3、bybit 只有全体账户。 */
export const TILT_ROW_COUNT = 7;
export const MAX_BATCH_ITEMS = 6;

export const TiltRowSchema = z.object({
  venue: CexVenueSchema,
  kind: z.enum(RATIO_KINDS),
  long_share_pct: Pct100.nullable(),
  /** 较 1 小时 / 24 小时前的变化，百分点。 */
  d1h: z.number().nullable(),
  d24h: z.number().nullable(),
  /** 在自身历史里的分位与 z 值；样本不足或这一行已停更为 null。 */
  pctl: Pct100.nullable(),
  z: z.number().nullable(),
  /** 数据点时刻；停更时明显早于块的 as_of_ms。 */
  as_of_ms: EpochMs.nullable(),
});
export type TiltRow = z.infer<typeof TiltRowSchema>;

export const TiltDerivedSchema = z.object({
  venue: CexVenueSchema,
  /** 户均仓位比：大户里平均一个多头户的仓位是一个空头户的几倍。 */
  size_ratio: PositiveNumber.nullable(),
  /** 大户账户占比 − 全体账户占比，百分点。 */
  divergence_pp: z.number().nullable(),
  /** 净多指数，−1 到 1；只是指数，不能换算成币数量。 */
  net_long_index: z.number().min(-1).max(1).nullable(),
});
export type TiltDerived = z.infer<typeof TiltDerivedSchema>;

export const CexTiltSchema = z.object({
  rows: z.array(TiltRowSchema).length(TILT_ROW_COUNT),
  /** 固定 2 行：binance、okx。 */
  derived: z.array(TiltDerivedSchema).length(2),
  consensus: z.object({
    /** 缺任一所的 z 值时为 null。 */
    label: z.enum(TILT_LABELS).nullable(),
    z_binance: z.number().nullable(),
    z_okx: z.number().nullable(),
    z_min: PositiveNumber,
  }),
  /** 各所「大户」的定义，卡片小字展示。 */
  notes: z.array(z.string()),
});
export type CexTilt = z.infer<typeof CexTiltSchema>;

export const BatchItemSchema = z.object({
  /** "{venue}:{side}:{首小时开盘时刻}"。 */
  id: z.string().regex(/^(binance|bybit|okx):(long|short|unknown):\d+$/),
  /** 主动方的方向，不是「谁持有」；方向不明时没有盈亏。 */
  side: z.enum(BATCH_SIDES),
  first_ms: EpochMs,
  /** 合并进来的显著小时数。 */
  hours: PositiveInt,
  /** 规模下限（不少于）。 */
  size_btc: PositiveNumber,
  size_usd_m: NonNegNumber,
  cost_lo: PositiveNumber,
  cost_mid: PositiveNumber,
  cost_hi: PositiveNumber,
  range_lo: PositiveNumber,
  range_hi: PositiveNumber,
  confidence: z.enum(["high", "mid", "low"]),
  retained_pct: Pct100.nullable(),
  /** lots 按在场 lot 分摊；net_oi 缺买卖量时退化为 OI 净变化。 */
  retained_method: z.enum(["lots", "net_oi"]),
  pnl_pct: z.number().nullable(),
  status: z.enum(BATCH_STATUSES),
  status_label: NonEmptyString,
  status_since_ms: EpochMs,
  /** 只有 cleared 有值。 */
  cleared_reason: z.enum(["stop", "profit", "flat"]).nullable(),
  cross_venue: z.boolean(),
  /** HL 数据不可用时为 null。 */
  hl_resonance: z.boolean().nullable(),
});
export type BatchItem = z.infer<typeof BatchItemSchema>;

export const VenueLotsSchema = z.object({
  long_btc: NonNegNumber,
  short_btc: NonNegNumber,
  long_in_profit_pct: Pct100.nullable(),
  short_in_profit_pct: Pct100.nullable(),
  window_h: PositiveNumber,
});
export type VenueLots = z.infer<typeof VenueLotsSchema>;

export const VenueBatchesSchema = z.object({
  venue: CexVenueSchema,
  /** warming 积累中；disabled 已被配置剔除。 */
  state: z.enum(["ok", "warming", "disabled"]),
  baseline_btc: PositiveNumber.nullable(),
  valid_hours: NonNegInt,
  /** 按 size_btc 降序。 */
  items: z.array(BatchItemSchema).max(MAX_BATCH_ITEMS),
  /** 没有样本，或该所数据断更（见 unavailable 的 venue_stale）时为 null。 */
  lots: VenueLotsSchema.nullable(),
});
export type VenueBatches = z.infer<typeof VenueBatchesSchema>;

export const CexPositionsBlockSchema = z.object({
  symbol: NonEmptyString,
  /** 币安 U 本位永续最近一根已收盘 1 分钟条的收盘价。 */
  price: PositiveNumber.nullable(),
  /** 本轮计算的时刻，不是各所数据的时刻。 */
  as_of_ms: EpochMs,
  rule_version: NonEmptyString,
  tilt: CexTiltSchema,
  /** 固定顺序同 CEX_VENUES。 */
  batches: z.array(VenueBatchesSchema).length(CEX_VENUES.length),
  unavailable: z.array(UnavailableItemSchema),
});
export type CexPositionsBlock = z.infer<typeof CexPositionsBlockSchema>;

import { z } from "zod";

import { EpochMs, NonEmptyString, NonNegNumber, PositiveNumber } from "./primitives.ts";

/** 单位约定：*_pct 百分数，d1/d4/d24 为百分点变化，*_btc 为币数量，*_m 为百万美元。 */

export const FUNDING_VENUES = ["binance", "bybit", "okx", "hyperliquid"] as const;
export const OI_VENUES = ["total", "binance_usdm", "bybit", "okx", "binance_coinm", "hyperliquid"] as const;
export const SPOT_VENUES = ["binance", "coinbase"] as const;
export const BASIS_VENUES = ["binance", "bybit", "okx"] as const;
export const FUNDING_TONES = ["bullish", "bearish", "neutral", "caution"] as const;
export type FundingTone = (typeof FUNDING_TONES)[number];

const Nullable = z.number().nullable();

export const FundingRowSchema = z.object({
  venue: z.enum(FUNDING_VENUES),
  /** 当前费率折成 8 小时等效。 */
  rate_8h_pct: Nullable,
  /** 该合约实际结算间隔（小时）。 */
  interval_h: PositiveNumber.nullable(),
  d1: Nullable,
  d4: Nullable,
  d24: Nullable,
  oi_d4_pct: Nullable,
  px_d4_pct: Nullable,
  state_code: z.string().nullable(),
  state_label: z.string().nullable(),
  tone: z.enum(FUNDING_TONES).nullable(),
});
export type FundingRow = z.infer<typeof FundingRowSchema>;

/** 近 24h 逐小时 OI 归因，五项都是 |ΔOI| 的币数量。 */
export const OiFlowSchema = z.object({
  open_long: NonNegNumber,
  close_long: NonNegNumber,
  open_short: NonNegNumber,
  close_short: NonNegNumber,
  unknown: NonNegNumber,
});
export type OiFlow = z.infer<typeof OiFlowSchema>;

export const OiRowSchema = z.object({
  venue: z.enum(OI_VENUES),
  oi_btc: NonNegNumber.nullable(),
  oi_usd_m: NonNegNumber.nullable(),
  d4_btc: Nullable,
  d24_btc: Nullable,
  d24_pct: Nullable,
  /** 没有成交流（CVD）的场所为 null。 */
  flow_24h: OiFlowSchema.nullable(),
  verdict: z.string().nullable(),
});
export type OiRow = z.infer<typeof OiRowSchema>;

export const ZoneSchema = z.object({
  lo: PositiveNumber,
  hi: PositiveNumber,
  net_btc: z.number(),
  side: z.enum(["buy", "sell"]),
});
export type Zone = z.infer<typeof ZoneSchema>;

export const WallSchema = z.object({
  side: z.enum(["bid", "ask"]),
  price: PositiveNumber,
  btc: NonNegNumber,
  usd_m: NonNegNumber,
  /** 上一轮同价位已存在为 stable。 */
  persistence: z.enum(["stable", "new"]),
});
export type Wall = z.infer<typeof WallSchema>;

export const SpotRowSchema = z.object({
  venue: z.enum(SPOT_VENUES),
  net_24h_btc: Nullable,
  buy_24h_btc: NonNegNumber.nullable(),
  sell_24h_btc: NonNegNumber.nullable(),
  base_7d_btc: Nullable,
  base_30d_btc: Nullable,
  /** 主动净买入速率，币 / 小时。 */
  rate_1h: Nullable,
  rate_4h: Nullable,
  rate_24h: Nullable,
  zones_24h: z.array(ZoneSchema).max(3),
  zones_72h: z.array(ZoneSchema).max(3),
  walls: z.array(WallSchema).max(6),
});
export type SpotRow = z.infer<typeof SpotRowSchema>;

export const BasisVenueRowSchema = z.object({
  venue: z.enum(BASIS_VENUES),
  val_pct: Nullable,
});

export const BasisPointSchema = z.object({
  ts_ms: EpochMs,
  val_pct: z.number(),
});
export type BasisPoint = z.infer<typeof BasisPointSchema>;

export const BASIS_ALERTS = ["none", "regular", "super"] as const;
export type BasisAlert = (typeof BASIS_ALERTS)[number];

export const BasisInfoSchema = z.object({
  val_pct: Nullable,
  z30: Nullable,
  mean30_pct: Nullable,
  std30_pct: NonNegNumber.nullable(),
  d1: Nullable,
  d4: Nullable,
  d24: Nullable,
  min24_pct: Nullable,
  max24_pct: Nullable,
  alert: z.enum(BASIS_ALERTS),
  venues: z.array(BasisVenueRowSchema),
  series_24h: z.array(BasisPointSchema).max(1440),
});
export type BasisInfo = z.infer<typeof BasisInfoSchema>;

export const DerivativesBlockSchema = z.object({
  funding: z.array(FundingRowSchema),
  oi: z.array(OiRowSchema),
  spot: z.array(SpotRowSchema),
  basis: BasisInfoSchema,
  rule_version: NonEmptyString,
});
export type DerivativesBlock = z.infer<typeof DerivativesBlockSchema>;

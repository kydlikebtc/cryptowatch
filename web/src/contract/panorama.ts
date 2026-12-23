import { z } from "zod";

import { Pct100 } from "./chainBase.ts";
import { EpochMs, NonEmptyString, NonNegInt, NonNegNumber, PositiveInt, PositiveNumber } from "./primitives.ts";

/**
 * panorama 块（`panorama-1.0`，cadence 60s）：主战区全景图。与 packages/contract 的 panorama.py 一一对应。
 *
 * - `col` 是列下标（0 起），列起点 = start_ms + col × col_ms；`bin_px` 是价格桶下沿。
 * - 单元按 (col, bin_px[, tier]) 升序；每层每视图至多 1,200 个。
 * - 层为 null 表示该视图没有这一层的数据。
 * - `net`、`quad` 是全市场推断，`hl` 是被追踪地址实测，`big` 是大额主动成交（不叫「巨鲸」）。
 */

export const PANORAMA_VIEW_IDS = ["1h", "4h", "12h", "24h", "72h", "7d"] as const;
export const PanoramaViewIdSchema = z.enum(PANORAMA_VIEW_IDS);
export type PanoramaViewId = z.infer<typeof PanoramaViewIdSchema>;

export const MAX_LAYER_CELLS = 1200;

/** [open_ms, open, high, low, close, vol_btc] */
export const CandleSchema = z.tuple([
  EpochMs,
  PositiveNumber,
  PositiveNumber,
  PositiveNumber,
  PositiveNumber,
  NonNegNumber,
]);
export type Candle = z.infer<typeof CandleSchema>;

/** [col, bin_px, net_btc]，买为正。 */
export const NetCellSchema = z.tuple([NonNegInt, NonNegNumber, z.number()]);
export type NetCell = z.infer<typeof NetCellSchema>;

const FlowCellSchema = z.tuple([
  NonNegInt,
  NonNegNumber,
  NonNegNumber,
  NonNegNumber,
  NonNegNumber,
  NonNegNumber,
]);
/** [col, bin_px, open_long, close_long, open_short, close_short]，|ΔOI| 币数量，单边。 */
export const QuadCellSchema = FlowCellSchema;
export type QuadCell = z.infer<typeof QuadCellSchema>;
/** [col, bin_px, l_add, l_sub, s_add, s_sub]：多头加 / 减、空头加 / 减，币数量。 */
export const HlCellSchema = FlowCellSchema;
export type HlCell = z.infer<typeof HlCellSchema>;

/** [col, bin_px, tier, buy_btc, sell_btc]；tier 1–3 对应 tiers_usd 的三档。 */
export const BigCellSchema = z.tuple([
  NonNegInt,
  NonNegNumber,
  z.int().min(1).max(3),
  NonNegNumber,
  NonNegNumber,
]);
export type BigCell = z.infer<typeof BigCellSchema>;

export const NetLayerSchema = z.object({
  venues_used: z.array(z.string()),
  cells: z.array(NetCellSchema).max(MAX_LAYER_CELLS),
});
export type NetLayer = z.infer<typeof NetLayerSchema>;

export const QuadLayerSchema = z.object({
  /** 方向不明、没有入图的占比。 */
  unknown_pct: Pct100.nullable(),
  cells: z.array(QuadCellSchema).max(MAX_LAYER_CELLS),
});
export type QuadLayer = z.infer<typeof QuadLayerSchema>;

export const HlLayerSchema = z.object({
  min_pos_usd: PositiveNumber,
  cells: z.array(HlCellSchema).max(MAX_LAYER_CELLS),
});
export type HlLayer = z.infer<typeof HlLayerSchema>;

export const BigLayerSchema = z.object({
  tiers_usd: z.tuple([PositiveNumber, PositiveNumber, PositiveNumber]),
  /** 采集上线时刻；更早没有数据。 */
  since_ms: EpochMs,
  cells: z.array(BigCellSchema).max(MAX_LAYER_CELLS),
});
export type BigLayer = z.infer<typeof BigLayerSchema>;

/** 时间泳道：每个数组的长度都等于视图的 cols，缺的列为 null。 */
export const PanoramaLanesSchema = z.object({
  /** 每列的主动净量，不是累计值。 */
  cvd_btc: z.array(z.number().nullable()),
  /** 列末的三所 OI 合计（单边）；1h 视图全部为 null。 */
  oi_btc: z.array(NonNegNumber.nullable()),
  liq_long_usd_m: z.array(NonNegNumber.nullable()),
  liq_short_usd_m: z.array(NonNegNumber.nullable()),
  /** 强平额含抽样流、只是下限；没有强平数据为 null。 */
  liq_lower_bound: z.boolean().nullable(),
});
export type PanoramaLanes = z.infer<typeof PanoramaLanesSchema>;

export const PanoramaViewSchema = z.object({
  id: PanoramaViewIdSchema,
  col_ms: PositiveInt,
  cols: PositiveInt,
  start_ms: EpochMs,
  bin_usd: PositiveNumber,
  /** 主场所 K 线，按 open_ms 升序；缺的列直接缺失，不补。 */
  candles: z.array(CandleSchema),
  net: NetLayerSchema.nullable(),
  quad: QuadLayerSchema.nullable(),
  hl: HlLayerSchema.nullable(),
  big: BigLayerSchema.nullable(),
  lanes: PanoramaLanesSchema,
});
export type PanoramaView = z.infer<typeof PanoramaViewSchema>;

export const PanoramaBlockSchema = z.object({
  symbol: NonEmptyString,
  as_of_ms: EpochMs,
  rule_version: NonEmptyString,
  /** K 线来源，如 "binance.perp"。 */
  primary_venue: NonEmptyString,
  /** 固定六个，顺序同 PANORAMA_VIEW_IDS。 */
  views: z.array(PanoramaViewSchema).length(PANORAMA_VIEW_IDS.length),
});
export type PanoramaBlock = z.infer<typeof PanoramaBlockSchema>;

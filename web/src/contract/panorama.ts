import { z } from "zod";

import { EpochMs, NonEmptyString, NonNegInt, NonNegNumber, Pct100, PositiveInt, PositiveNumber } from "./primitives.ts";

/**
 * panorama 块（`panorama-1.1`，cadence 60s）：主战区全景图。与 packages/contract 的 panorama.py 一一对应。
 * 1.1 加了视图的 `live_candle`、`hl_entry` 与 `hl_entry_gap`，都带默认值，1.0 的快照仍能解析。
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

/** 一侧的加仓统计：只按窗口内的加仓算，不扣之后的减仓。 */
export const EntrySideSchema = z.object({
  /** 按加仓量加权的均价。 */
  avg_px: PositiveNumber,
  add_btc: PositiveNumber,
  /** 加仓价位处在亏损一侧的那部分加仓量 × ref_px，百万美元。 */
  trapped_usd_m: NonNegNumber,
  /** 加过仓的户数。 */
  n: PositiveInt,
});
export type EntrySide = z.infer<typeof EntrySideSchema>;

/** 视图窗口内被追踪地址的加仓统计；户数太少的一侧为 null。 */
export const HlEntryStatsSchema = z
  .object({
    /** 判断加仓价位盈亏的参考价。 */
    ref_px: PositiveNumber,
    long: EntrySideSchema.nullable(),
    short: EntrySideSchema.nullable(),
    /** 统计实际从何时起；覆盖了整个窗口时等于视图左边界。中途停机的空档不体现；不知道为 null。 */
    since_ms: EpochMs.nullable().default(null),
    /** 一侧至少要有几户加过仓才给统计；不知道为 null。 */
    min_addresses: PositiveInt.nullable().default(null),
  })
  .refine((v) => v.long !== null || v.short !== null, "long 与 short 至少一侧有值")
  .refine(
    ({ long, short, min_addresses: floor }) =>
      floor === null || [long, short].every((side) => side === null || side.n >= floor),
    "户数少于 min_addresses 的一侧应为 null",
  );
export type HlEntryStats = z.infer<typeof HlEntryStatsSchema>;

/** 没有加仓统计的原因：HL 停用 / 没有新鲜的 HL 标记价 / 两侧加过仓的户数都不到规则下限。 */
export const HL_ENTRY_GAPS = ["source_off", "mark_stale", "few_addresses"] as const;
export const HlEntryGapSchema = z.enum(HL_ENTRY_GAPS);
export type HlEntryGap = z.infer<typeof HlEntryGapSchema>;

export const PanoramaViewSchema = z
  .object({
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
    /** 当前还没收盘的那一列，紧贴在视图右边界之外；没有或旧快照为 null。 */
    live_candle: CandleSchema.nullable().default(null),
    hl_entry: HlEntryStatsSchema.nullable().default(null),
    /** `hl_entry` 为 null 的原因；`hl_entry` 有值时为 null，两个都是 null 表示旧快照不知道。 */
    hl_entry_gap: HlEntryGapSchema.nullable().default(null),
  })
  .refine((v) => v.live_candle === null || v.live_candle[0] === v.start_ms + v.cols * v.col_ms, {
    error: "live_candle 的 open_ms 必须等于视图右边界",
    path: ["live_candle"],
  })
  .refine((v) => v.hl_entry === null || v.hl_entry_gap === null, {
    error: "hl_entry 有值时 hl_entry_gap 必须为 null",
    path: ["hl_entry_gap"],
  })
  .refine(
    ({ hl_entry: entry, start_ms, cols, col_ms }) =>
      entry === null ||
      entry.since_ms === null ||
      (entry.since_ms >= start_ms && entry.since_ms < start_ms + cols * col_ms),
    { error: "hl_entry.since_ms 必须落在视图窗口内", path: ["hl_entry", "since_ms"] },
  );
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

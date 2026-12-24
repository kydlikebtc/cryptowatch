import { z } from "zod";

import {
  AddrIdSchema,
  AddrShortSchema,
  ChainEventIdSchema,
  PositionSideSchema,
} from "./chainBase.ts";
import { DataHealthSchema } from "./core.ts";
import { EpochMs, NonEmptyString, NonNegInt, NonNegNumber, Pct100, PositiveInt, PositiveNumber } from "./primitives.ts";

/**
 * hl_positions 块（`hl_positions-1.1`，cadence 60s）：Hyperliquid 逐户持仓层，全部是**实测**。
 * 与 packages/contract 的 hl_positions.py 一一对应。1.1 给群体加了两侧明细与净变化，都带默认值。
 *
 * `coverage.state` 决定哪些部分可用：
 * - census（覆盖率 < 30% 或算不出）：liq_map、quadrants、net_upnl_pct、cost_bands 都为 null；
 * - warming（30%–70%）：只有 liq_map.magnet 为 null；
 * - ok / degraded：都给，但覆盖率低于 70% 时 magnet 仍为 null。
 */

export const COVERAGE_STATES = ["census", "warming", "ok", "degraded"] as const;
export type CoverageState = (typeof COVERAGE_STATES)[number];

export const QUADRANT_IDS = [
  "long_profit",
  "long_underwater",
  "short_profit",
  "short_underwater",
] as const;
export type QuadrantId = (typeof QUADRANT_IDS)[number];

export const COST_BAND_STATES = [
  "at_price",
  "mixed",
  "long_profit_below",
  "long_trapped_above",
  "short_trapped_below",
  "short_profit_above",
] as const;
export type CostBandState = (typeof COST_BAND_STATES)[number];

/** 画像标签（自定基线 · 实验规则）。 */
export const HL_TAGS = ["smart", "weak", "mm", "neutral"] as const;
export const HlTagSchema = z.enum(HL_TAGS);
export type HlTag = z.infer<typeof HlTagSchema>;

/** 群体：四个标签加鲸群体；鲸与标签群体有重叠，不能相加。 */
export const HL_GROUPS = [...HL_TAGS, "whale"] as const;
export type HlGroup = (typeof HL_GROUPS)[number];

export const MOVE_ACTIONS = ["open", "add", "reduce", "close", "flip"] as const;
export const MoveActionSchema = z.enum(MOVE_ACTIONS);
export type MoveAction = z.infer<typeof MoveActionSchema>;

export const MAX_SMART_EVENTS = 40;
export const MAX_HL_LIQ_EVENTS = 20;
export const MAX_COST_BANDS = 40;

export const HlCoverageSchema = z.object({
  /** 被追踪仓位 ÷ 全市场 OI × 100，分子分母都是多空两侧之和；取不到 OI 为 null，可能略超过 100。 */
  pct: NonNegNumber.nullable(),
  tracked_usd_m: NonNegNumber.nullable(),
  oi_usd_m: NonNegNumber.nullable(),
  oi_basis: z.literal("two_sided"),
  tracked_n: NonNegInt,
  hot_n: NonNegInt,
  /** 有仓位但超过新鲜度时限、没有计入的户数。 */
  stale_n: NonNegInt,
  universe_n: NonNegInt,
  /** 达到清算地图门槛、但接口不给强平价的名义额占比。 */
  liq_px_missing_pct: Pct100.nullable(),
  state: z.enum(COVERAGE_STATES),
});
export type HlCoverage = z.infer<typeof HlCoverageSchema>;

export const LiqMapBinSchema = z.object({
  /** 价位桶下沿。 */
  px: PositiveNumber,
  long_usd_m: NonNegNumber,
  short_usd_m: NonNegNumber,
  n: PositiveInt,
});
export type LiqMapBin = z.infer<typeof LiqMapBinSchema>;

export const LiqMagnetSchema = z.object({
  /** (上方 − 下方) ÷ (上方 + 下方)，−1 到 1。 */
  bias: z.number().min(-1).max(1),
  up_w_m: NonNegNumber,
  dn_w_m: NonNegNumber,
  /** 上 / 下方最重一档的价位：档中点，且一定在现价的对应一侧；那一侧没有仓位为 null。 */
  up_px: PositiveNumber.nullable(),
  dn_px: PositiveNumber.nullable(),
  label: z.enum(["up", "down", "balanced"]),
  range_pct: PositiveNumber,
});
export type LiqMagnet = z.infer<typeof LiqMagnetSchema>;

export const LiqMapSchema = z.object({
  bin_usd: PositiveNumber,
  min_pos_usd: PositiveNumber,
  range_pct: PositiveNumber,
  /** 非空档，按 px 升序。 */
  bins: z.array(LiqMapBinSchema),
  /** 待清算额不够多或覆盖率不足 70% 时为 null——不是「平衡」。 */
  magnet: LiqMagnetSchema.nullable(),
});
export type LiqMap = z.infer<typeof LiqMapSchema>;

export const PnlQuadrantSchema = z.object({
  id: z.enum(QUADRANT_IDS),
  n: NonNegInt,
  ntl_usd_m: NonNegNumber,
  /** 按当前标记价重算的浮盈亏，亏损为负。 */
  upnl_usd_m: z.number(),
  share_pct: Pct100.nullable(),
  top_band_lo: PositiveNumber.nullable(),
});
export type PnlQuadrant = z.infer<typeof PnlQuadrantSchema>;

export const CostBandSchema = z.object({
  lo: NonNegNumber,
  hi: PositiveNumber,
  long_usd_m: NonNegNumber,
  short_usd_m: NonNegNumber,
  n: PositiveInt,
  state_code: z.enum(COST_BAND_STATES),
  state_label: NonEmptyString,
  /** 「原班地址」的剩仓比例；样本不足为 null。 */
  cohort_remain_pct: Pct100.nullable(),
  /** 近 1 小时加 / 减仓额：只有现价所在带有值，其余为 null。 */
  add_1h_usd_m: NonNegNumber.nullable(),
  sub_1h_usd_m: NonNegNumber.nullable(),
});
export type CostBand = z.infer<typeof CostBandSchema>;

/** 窗口内一个群体净仓位的变化拆成两部分，币数量、多为正；两者之和就是净仓位的变化。 */
export const GroupFlowSchema = z.object({
  /** 这些地址自己加减仓造成的。 */
  traded_net_btc: z.number(),
  /** 新纳入追踪、或标签变化进出本群体造成的。 */
  enrolled_net_btc: z.number(),
  traded_n: NonNegInt,
});
export type GroupFlow = z.infer<typeof GroupFlowSchema>;

/** 一个群体当前的持仓；1.1 新增的键默认 null = 旧快照不知道。 */
export const TagGroupSchema = z
  .object({
    tag: z.enum(HL_GROUPS),
    n: NonNegInt,
    long_usd_m: NonNegNumber,
    short_usd_m: NonNegNumber,
    /** 两侧户数，合计等于 n。 */
    long_n: NonNegInt.nullable().default(null),
    short_n: NonNegInt.nullable().default(null),
    /** 按仓位数量加权的开仓均价；该侧没有仓位为 null。 */
    long_avg_px: PositiveNumber.nullable().default(null),
    short_avg_px: PositiveNumber.nullable().default(null),
    long_upnl_usd_m: z.number().nullable().default(null),
    short_upnl_usd_m: z.number().nullable().default(null),
    /** 浮盈户数占比；该侧没有仓位为 null，不是 0。 */
    long_win_pct: Pct100.nullable().default(null),
    short_win_pct: Pct100.nullable().default(null),
    /** 数据不满整个窗口时整项为 null。 */
    flow_1h: GroupFlowSchema.nullable().default(null),
    flow_24h: GroupFlowSchema.nullable().default(null),
  })
  .refine((v) => (v.long_n === null) === (v.short_n === null), "long_n 与 short_n 必须同时为 null 或同时有值")
  .refine(
    (v) => v.long_n === null || v.short_n === null || v.long_n + v.short_n === v.n,
    "long_n 与 short_n 合计必须等于 n",
  )
  .refine(
    (v) => v.long_n !== 0 || (v.long_avg_px === null && v.long_win_pct === null),
    "没有多头时 long_avg_px 与 long_win_pct 必须为 null",
  )
  .refine(
    (v) => v.short_n !== 0 || (v.short_avg_px === null && v.short_win_pct === null),
    "没有空头时 short_avg_px 与 short_win_pct 必须为 null",
  );
export type TagGroup = z.infer<typeof TagGroupSchema>;

export const RecentMoveSchema = z.object({
  ts_ms: EpochMs,
  action: MoveActionSchema,
  side: PositionSideSchema,
  delta_btc: NonNegNumber,
});
export type RecentMove = z.infer<typeof RecentMoveSchema>;

export const RecentPnlSchema = z.object({
  pnl_usd: z.number(),
  rounds_n: NonNegInt,
  win_rate_pct: Pct100.nullable(),
});
export type RecentPnl = z.infer<typeof RecentPnlSchema>;

export const SmartEventSchema = z.object({
  id: ChainEventIdSchema,
  ts_ms: EpochMs,
  addr_id: AddrIdSchema,
  addr_short: AddrShortSchema,
  /** 画像未完成为 null（显示「画像中」）。 */
  tag: HlTagSchema.nullable(),
  is_whale: z.boolean(),
  action: MoveActionSchema,
  /** 动作后的持仓方向；平仓为被平掉的方向。 */
  side: PositionSideSchema,
  /** 变动数量的绝对值；反手为旧仓与新仓之和。 */
  delta_btc: NonNegNumber,
  delta_usd_m: NonNegNumber,
  /** 动作后的仓位绝对值；平仓为 0。 */
  pos_btc: NonNegNumber,
  pos_usd_m: NonNegNumber,
  price: PositiveNumber,
  /** 以下三项在确认轮询完成前、或已无仓位时为 null。 */
  leverage: PositiveNumber.nullable(),
  entry_px: PositiveNumber.nullable(),
  liq_px: PositiveNumber.nullable(),
  confirmed: z.boolean(),
  /** 该地址之前的至多 5 次动作，最新在前。 */
  recent: z.array(RecentMoveSchema).max(5),
  d7: RecentPnlSchema.nullable(),
});
export type SmartEvent = z.infer<typeof SmartEventSchema>;

export const HlLiqEventSchema = z.object({
  id: ChainEventIdSchema,
  ts_ms: EpochMs,
  addr_id: AddrIdSchema,
  addr_short: AddrShortSchema,
  side: PositionSideSchema,
  size_btc: PositiveNumber,
  price: PositiveNumber,
  ntl_usd_m: NonNegNumber,
  method: z.string().nullable(),
  closed_pnl_usd: z.number().nullable(),
  prev_account_value_usd: NonNegNumber.nullable(),
  /** |已实现盈亏| ÷ 强平前账户价值 × 100，可能超过 100。 */
  damage_pct: NonNegNumber.nullable(),
});
export type HlLiqEvent = z.infer<typeof HlLiqEventSchema>;

export const HlPositionsBlockSchema = z.object({
  symbol: NonEmptyString,
  /** HL 标记价。 */
  price: PositiveNumber.nullable(),
  as_of_ms: EpochMs,
  rule_version: NonEmptyString,
  /** 画像规则版本（实验规则），卡片上要标出。 */
  profile_rule_version: NonEmptyString,
  coverage: HlCoverageSchema,
  liq_map: LiqMapSchema.nullable(),
  /** 固定 4 行，顺序同 QUADRANT_IDS。 */
  quadrants: z.array(PnlQuadrantSchema).length(QUADRANT_IDS.length).nullable(),
  net_upnl_pct: z.number().nullable(),
  /** 按 lo 降序。 */
  cost_bands: z.array(CostBandSchema).max(MAX_COST_BANDS).nullable(),
  /** 固定 5 行，顺序同 HL_GROUPS。 */
  tags: z.array(TagGroupSchema).length(HL_GROUPS.length),
  /** 最新在前。 */
  smart_events: z.array(SmartEventSchema).max(MAX_SMART_EVENTS),
  /** 只含已确认的强平，最新在前。 */
  liq_events: z.array(HlLiqEventSchema).max(MAX_HL_LIQ_EVENTS),
  /** 数据署名，非空时在卡组页脚展示。 */
  attributions: z.array(z.string()),
  data_health: z.array(DataHealthSchema),
});
export type HlPositionsBlock = z.infer<typeof HlPositionsBlockSchema>;

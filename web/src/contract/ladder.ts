import { z } from "zod";

import { EpochMs, NonEmptyString, PositiveNumber } from "./primitives.ts";
import { Dir3Schema } from "./range.ts";

/**
 * ladder 块（`ladder-1.1`）。1.1 相对 1.0 只加了三个键：条目的 `time_ms` / `dir` 与块的 `view_pct`。
 * 这三个键带默认值，所以 1.0 的 payload 仍能解析（与 packages/contract 的 ladder.py 一致）。
 */

export const LADDER_SIDES = ["upcoming", "past"] as const;
export type LadderSide = (typeof LADDER_SIDES)[number];

/** 1.0 的 payload 没有 `view_pct` 时采用的默认值，与契约包的 DEFAULT_VIEW_PCT 相同。 */
export const DEFAULT_VIEW_PCT = 15;

export const LadderCategorySchema = z.object({
  /** upcoming：structure / naked_poc / options / orderbook / range；past：div_trap / pivot / breakout。 */
  id: NonEmptyString,
  name: NonEmptyString,
  side: z.enum(LADDER_SIDES),
});
export type LadderCategory = z.infer<typeof LadderCategorySchema>;

export const LadderItemSchema = z.object({
  price: PositiveNumber,
  /** 类别 id，必须出现在 categories 里。 */
  cat: NonEmptyString,
  label: NonEmptyString,
  detail: z.string(),
  strength: z.enum(["high", "med"]),
  priority: z.int().min(0).max(100),
  side: z.enum(["support", "resistance", "neutral"]),
  amount_m: z.number().nullable(),
  /** 悬停明细，[键, 值] 对。 */
  kv: z.array(z.tuple([z.string(), z.string()])),
  /** 已发生条目的发生时刻；未发生条目为 null。 */
  time_ms: EpochMs.nullable().default(null),
  /** 已发生条目的方向：1 偏多 / 向上，-1 偏空 / 向下，0 无方向；未发生条目为 null。 */
  dir: Dir3Schema.nullable().default(null),
});
export type LadderItem = z.infer<typeof LadderItemSchema>;

export const LadderBlockSchema = z.object({
  /** 生成时的现价；页面上的现价行以实时价为准。 */
  price: PositiveNumber.nullable(),
  /** 服务端聚合条目时用的桶宽，美元。 */
  bucket_usd: PositiveNumber,
  categories: z.array(LadderCategorySchema),
  upcoming: z.array(LadderItemSchema),
  /** 已发生结构：背离与套单成本区、已确认拐点、破位位与已命中目标。每条带 time_ms 与 dir。 */
  past: z.array(LadderItemSchema),
  /** 默认只显示现价 ±view_pct% 内的条目（可切换「显示全部」）。 */
  view_pct: PositiveNumber.default(DEFAULT_VIEW_PCT),
});
export type LadderBlock = z.infer<typeof LadderBlockSchema>;

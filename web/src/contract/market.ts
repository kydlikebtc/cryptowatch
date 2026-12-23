import { z } from "zod";

import { DataHealthSchema } from "./core.ts";
import { PositiveNumber } from "./primitives.ts";
import { SymbolSchema } from "./price.ts";

/** 单位约定：价格为美元，*_pct 为百分数，波动率（dvol / skew）为百分数，*_m 为百万美元。 */

/** 期权交割日，ISO 日期（UTC），如 "2026-12-25"。 */
export const ExpiryDate = z.string().regex(/^\d{4}-\d{2}-\d{2}$/);

const Unit = z.number().min(0).max(1);

export const OptionsKpiSchema = z.object({
  dvol: z.number().nullable(),
  skew_25d_7d: z.number().nullable(),
  pc_ratio_oi: z.number().nullable(),
  gex_m: z.number().nullable(),
  gamma_flip: z.number().nullable(),
});
export type OptionsKpi = z.infer<typeof OptionsKpiSchema>;

/** 痛点磁吸 = dist_atr × decay_w × oi_share；仅剩余 ≤ 168h 的交割日才有。 */
export const MaxpainPullSchema = z.object({
  pull: z.number(),
  mp_px: PositiveNumber,
  rem_h: z.number().min(0).max(168),
  expiry: ExpiryDate,
  oi_share: Unit,
  dist_atr: z.number(),
  decay_w: Unit,
});
export type MaxpainPull = z.infer<typeof MaxpainPullSchema>;

export const MA55_BIASES = ["long_only", "short_only"] as const;

export const MarketBlockSchema = z.object({
  symbol: SymbolSchema,
  price: z.number().nullable(),
  change_24h_pct: z.number().nullable(),
  atr_1h: z.number().nullable(),
  atr_4h: z.number().nullable(),
  ma55_daily: z.number().nullable(),
  ma55_dist_pct: z.number().nullable(),
  ma55_bias: z.enum(MA55_BIASES).nullable(),
  cb_premium_usd: z.number().nullable(),
  cb_premium_pct: z.number().nullable(),
  options_kpi: OptionsKpiSchema,
  maxpain_pull: MaxpainPullSchema.nullable(),
  data_health: z.array(DataHealthSchema),
});
export type MarketBlock = z.infer<typeof MarketBlockSchema>;

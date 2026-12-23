import { z } from "zod";

import { ExpiryDate } from "./market.ts";
import { NonEmptyString, NonNegNumber, PositiveNumber } from "./primitives.ts";
import { SymbolSchema } from "./price.ts";

/** 单位约定：波动率（dvol / atm_iv / skew）为百分数，oi_share 为 0–1 小数，expected_move_* 是价位。 */

export const ExpiryRowSchema = z.object({
  expiry: ExpiryDate,
  /** 距交割的小时数。 */
  rem_h: NonNegNumber,
  oi_btc: NonNegNumber,
  oi_share: z.number().min(0).max(1),
  max_pain: PositiveNumber.nullable(),
  call_wall: PositiveNumber.nullable(),
  put_wall: PositiveNumber.nullable(),
  expected_move_up: PositiveNumber.nullable(),
  expected_move_dn: PositiveNumber.nullable(),
  atm_iv: PositiveNumber.nullable(),
});
export type ExpiryRow = z.infer<typeof ExpiryRowSchema>;

export const GexPointSchema = z.object({
  strike: PositiveNumber,
  gex_m: z.number(),
});
export type GexPoint = z.infer<typeof GexPointSchema>;

export const OPTION_LEVEL_KINDS = [
  "call_wall",
  "put_wall",
  "gamma_flip",
  "max_pain",
  "exp_move_up",
  "exp_move_dn",
  "pos_gamma_peak",
  "neg_gamma_peak",
] as const;

export const OptionLevelSchema = z.object({
  kind: z.enum(OPTION_LEVEL_KINDS),
  price: PositiveNumber,
  label: NonEmptyString,
  expiry: ExpiryDate.nullable(),
});
export type OptionLevel = z.infer<typeof OptionLevelSchema>;

export const OptionsBlockSchema = z.object({
  underlying: SymbolSchema,
  dvol: z.number().nullable(),
  skew_25d_7d: z.number().nullable(),
  pc_ratio_oi: NonNegNumber.nullable(),
  gex_total_m: z.number().nullable(),
  gamma_flip: PositiveNumber.nullable(),
  /** 做市商持仓方向假设（自定基线），原样展示。 */
  dealer_assumption: NonEmptyString,
  rule_version: NonEmptyString,
  expiries: z.array(ExpiryRowSchema),
  gex_profile: z.array(GexPointSchema),
  levels: z.array(OptionLevelSchema),
});
export type OptionsBlock = z.infer<typeof OptionsBlockSchema>;

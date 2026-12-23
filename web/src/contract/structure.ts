import { z } from "zod";

import { EpochMs, NonNegNumber, PositiveInt, PositiveNumber } from "./primitives.ts";

export const VP_PERIODS = ["month", "week", "day"] as const;
export type VpPeriod = (typeof VP_PERIODS)[number];

export const VA_RELS = ["above", "inside", "below"] as const;
export type VaRel = (typeof VA_RELS)[number];

/** 一个周期的成交量分布三线。 */
export const VpLevelsSchema = z.object({
  val: PositiveNumber,
  poc: PositiveNumber,
  vah: PositiveNumber,
  /** 档宽，美元。 */
  bin_usd: PositiveNumber,
  volume_btc: NonNegNumber,
  /** 现价相对价值区的位置。 */
  va_rel: z.enum(VA_RELS).nullable(),
});
export type VpLevels = z.infer<typeof VpLevelsSchema>;

/** cur = 当前未走完的周期，prev = 上一个完整周期；回补不足时整体为 null。 */
export const VpPairSchema = z.object({
  cur: VpLevelsSchema.nullable(),
  prev: VpLevelsSchema.nullable(),
});
export type VpPair = z.infer<typeof VpPairSchema>;

export const VpSetSchema = z.object({
  month: VpPairSchema,
  week: VpPairSchema,
  day: VpPairSchema,
});

export const NakedPocSchema = z.object({
  period: z.enum(VP_PERIODS),
  period_start_ms: EpochMs,
  price: PositiveNumber,
  /** 距今多少个周期。 */
  age_periods: PositiveInt,
});
export type NakedPoc = z.infer<typeof NakedPocSchema>;

export const StructureBlockSchema = z.object({
  vp: VpSetSchema,
  naked_pocs: z.array(NakedPocSchema),
  venues_used: z.array(z.string()),
});
export type StructureBlock = z.infer<typeof StructureBlockSchema>;

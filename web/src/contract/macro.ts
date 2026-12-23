import { z } from "zod";

import { EpochMs, NonEmptyString } from "./primitives.ts";

/** 宏观条目。available=false 时 value 为 null 且 reason 说明原因（未接入 / 拉取失败）。 */
export const MacroItemSchema = z.object({
  id: NonEmptyString,
  title: NonEmptyString,
  available: z.boolean(),
  reason: z.string().nullable(),
  value: z.number().nullable(),
  /** value 的单位，如 "usd_bn"（十亿美元）。 */
  unit: z.string().nullable(),
  change_7d_pct: z.number().nullable(),
  as_of_ms: EpochMs.nullable(),
  source: z.string().nullable(),
});
export type MacroItem = z.infer<typeof MacroItemSchema>;

export const MacroBlockSchema = z.object({
  items: z.array(MacroItemSchema),
});
export type MacroBlock = z.infer<typeof MacroBlockSchema>;

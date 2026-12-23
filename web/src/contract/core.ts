import { z } from "zod";

import { EpochMs, NonEmptyString, NonNegInt } from "./primitives.ts";

export const DataHealthSchema = z.object({
  /** 数据源，如 "binance.rest"。 */
  source: NonEmptyString,
  ok: z.boolean(),
  last_ok_ms: EpochMs.nullable(),
  latency_ms: NonNegInt.nullable(),
  error: z.string().nullable(),
});
export type DataHealth = z.infer<typeof DataHealthSchema>;

export const CoreBlockSchema = z.object({
  data_health: z.array(DataHealthSchema),
  notices: z.array(z.string()),
});
export type CoreBlock = z.infer<typeof CoreBlockSchema>;

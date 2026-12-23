import { z } from "zod";

import { EpochMs, PositiveNumber } from "./primitives.ts";

/** 标的 base 币种代号，大写，如 "BTC"。 */
export const SymbolSchema = z.string().regex(/^[A-Z0-9]{1,20}$/);

/** 实时价：不走信封，SSE 的 `price` 事件与 `GET /api/price` 都是这个形状。 */
export const PriceTickSchema = z.object({
  symbol: SymbolSchema,
  /** 最新成交价，美元（币安 U 本位永续）。 */
  price: PositiveNumber,
  /** 行情时刻（交易所事件时间；REST 兜底时为取数时刻）。 */
  ts_ms: EpochMs,
});
export type PriceTick = z.infer<typeof PriceTickSchema>;

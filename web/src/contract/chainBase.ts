import { z } from "zod";

import { NonEmptyString } from "./primitives.ts";

/** 链上持仓层（P3）各块共用的基础类型，与 packages/contract 的 chain_base.py 一一对应。 */

/** CEX 估算层的场所（均指 U 本位永续），也是各块里按场所排列时的固定顺序。 */
export const CEX_VENUES = ["binance", "bybit", "okx"] as const;
export const CexVenueSchema = z.enum(CEX_VENUES);
export type CexVenue = z.infer<typeof CexVenueSchema>;

export const PositionSideSchema = z.enum(["long", "short"]);
export type PositionSide = z.infer<typeof PositionSideSchema>;

/** 地址的稳定标识（sha256 前 12 位）；页面只当键用，不重算。 */
export const AddrIdSchema = z.string().regex(/^[0-9a-f]{12}$/);
/** 截断地址，如 "0x12ab…9f3c"；块里不会出现完整地址。 */
export const AddrShortSchema = z.string().regex(/^0x[0-9a-f]{4}…[0-9a-f]{4}$/);
export const ChainEventIdSchema = z.string().regex(/^[0-9a-f]{12}:\d+$/);

/** 0–100 的百分数。 */
export const Pct100 = z.number().min(0).max(100);

/** 一个「未接入 / 不可用」的条目：显示原因，不留空洞。 */
export const UnavailableItemSchema = z.object({
  /** 如 "defi_liq"、"cex_account_level"、"venue_disabled:okx"、"venue_stale:okx"（数据断更）。 */
  id: NonEmptyString,
  title: NonEmptyString,
  reason: NonEmptyString,
});
export type UnavailableItem = z.infer<typeof UnavailableItemSchema>;

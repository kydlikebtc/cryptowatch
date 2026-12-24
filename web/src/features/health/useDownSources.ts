import { useBlock, useNow } from "../../app/hooks.ts";
import { APP_CONFIG } from "../../config.ts";
import type { DataHealth } from "../../contract/index.ts";
import { downSourcesFor } from "./sourceCards.ts";
import type { CardId, DownSource } from "./sourceCards.ts";

const NONE: readonly DataHealth[] = [];

/**
 * 某张卡用到的数据源里断开的那些。行情侧看 market 块，链上侧看 hl_positions 块（两个服务各自上报）。
 * 刚回到页面、旧数据还在对账（loading）的那一侧先不判断。
 */
export function useDownSources(card: CardId): readonly DownSource[] {
  const market = useBlock("market");
  const chain = useBlock("hl_positions");
  const nowMs = useNow(APP_CONFIG.health.tickMs);
  const health = {
    market: market.status === "loading" ? NONE : (market.envelope?.payload.data_health ?? NONE),
    chain: chain.status === "loading" ? NONE : (chain.envelope?.payload.data_health ?? NONE),
  };
  return downSourcesFor(card, health, nowMs, APP_CONFIG.health);
}

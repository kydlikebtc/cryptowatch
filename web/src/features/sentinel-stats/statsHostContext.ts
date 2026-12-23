import { createContext, use } from "react";

import type { StatsKey } from "./statsModel.ts";

export interface SentinelStatsApi {
  /** 打开某条规则的「哨兵体检」抽屉；opener 是被点的按钮，关闭后焦点还给它。 */
  readonly open: (event: StatsKey, opener: HTMLElement) => void;
}

export const SentinelStatsContext = createContext<SentinelStatsApi | null>(null);

export function useSentinelStatsHost(): SentinelStatsApi {
  const api = use(SentinelStatsContext);
  if (!api) throw new Error("SentinelStatsBadge 必须放在 SentinelStatsHost 内");
  return api;
}

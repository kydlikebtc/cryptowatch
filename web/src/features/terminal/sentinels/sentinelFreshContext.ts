import { createContext, use } from "react";

const NONE: ReadonlySet<string> = new Set();

/** 正在高亮的哨兵事件 id；由 SentinelAlertsProvider 提供，外面没有它时一条都不高亮。 */
export const SentinelFreshContext = createContext<ReadonlySet<string>>(NONE);

export function useFreshSentinels(): ReadonlySet<string> {
  return use(SentinelFreshContext);
}

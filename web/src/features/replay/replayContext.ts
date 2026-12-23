import { createContext, use } from "react";

export interface ReplayApi {
  /** 正在回放的时刻（UTC 毫秒）；实时为 null。 */
  readonly atMs: number | null;
  /** 从实时进入回放，停在此刻所在的那一分钟。 */
  readonly enter: () => void;
  /** 换到另一个时刻。 */
  readonly moveTo: (atMs: number) => void;
  /** 回到实时。 */
  readonly exit: () => void;
}

export const ReplayContext = createContext<ReplayApi | null>(null);

/** 回放状态与操作；页面没有接上 ReplayProvider 时为 null。 */
export function useReplay(): ReplayApi | null {
  return use(ReplayContext);
}

/** 页面正在显示某个历史时刻：缺数据时要说「当时没有」，不能说「还没到」。 */
export function useReplaying(): boolean {
  return (useReplay()?.atMs ?? null) !== null;
}

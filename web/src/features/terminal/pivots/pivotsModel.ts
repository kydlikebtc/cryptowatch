import type { PendingPivot, PivotKind, PivotLevel, PivotPoint } from "../../../contract/index.ts";
import { fmtRatio } from "../../../lib/format.ts";

/** 三级拐点卡的取数：全部是纯函数。级别与用词同服务端（services/market 的 texts.py）。 */

export const LEVEL_TEXT: Readonly<Record<PivotLevel["level"], string>> = {
  small: "小级别",
  mid: "中级别",
  large: "大级别",
};

export const TIMEFRAME_TEXT: Readonly<Record<PivotLevel["timeframe"], string>> = {
  "4h": "4H",
  "1d": "日线",
  "1w": "周线",
};

export const KIND_TEXT: Readonly<Record<PivotKind, string>> = { high: "高点", low: "低点" };

/** 已确认拐点：契约里按确认时间升序，页面上最新的排最前。 */
export function confirmedLatestFirst(confirmed: readonly PivotPoint[]): readonly PivotPoint[] {
  return [...confirmed].sort((a, b) => b.confirmed_ms - a.confirmed_ms);
}

export interface PendingProgress {
  /** 回撤完成度（0–100），超过所需倍数时封顶在 100。 */
  readonly pct: number;
  /** 回撤已达到确认所需的幅度，但拐点还没确认。 */
  readonly reached: boolean;
  readonly text: string;
}

/**
 * 未确认极值离确认还差多少：最近收盘价自该极值的回撤 ÷ 确认所需的回撤（都以 ATR 为单位）。
 * 回撤可以先够而拐点仍未确认：换腿的那根 K 线上，新一腿的回撤不参与判定（一根 K 线至多确认
 * 一个拐点），要等下一根收盘——这时不写「100%」，直接说明在等什么。
 */
export function pendingProgress(pending: PendingPivot): PendingProgress {
  const reached = pending.retrace_atr >= pending.need_atr;
  const pct = Math.min(100, (pending.retrace_atr / pending.need_atr) * 100);
  const head = `已回撤 ${fmtRatio(pending.retrace_atr)} / 需 ${fmtRatio(pending.need_atr, 1)} × ATR`;
  const tail = reached ? " · 已达确认幅度，待下一根收盘确认" : `（${pct.toFixed(0)}%）`;
  return { pct, reached, text: `${head}${tail}` };
}

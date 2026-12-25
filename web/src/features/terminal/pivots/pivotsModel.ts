import type { PendingPivot, PivotContext, PivotKind, PivotLevel, PivotPoint } from "../../../contract/index.ts";
import { fmtPct, fmtRatio, fmtUsdM } from "../../../lib/format.ts";
import { fmtBtc } from "../../../lib/formatMarket.ts";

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

/**
 * 拐点确认那一刻的盘面，逐项写成短句：有哪项列哪项，0 照写；没有盘面的旧拐点为空。
 * 口径在服务端（契约 `PivotContext`），这里只管写法。
 */
export function contextItems(context: PivotContext | null): readonly string[] {
  if (context === null) return [];
  const { vol_x, perp_net_btc, spot_net_btc, oi_chg_pct, liq_long_usd_m, liq_short_usd_m, funding_pctile } = context;
  const items = [
    vol_x === null ? null : `量能 ${fmtRatio(vol_x)} 倍`,
    perp_net_btc === null ? null : `永续净买 ${fmtBtc(perp_net_btc, { signed: true })} BTC`,
    spot_net_btc === null ? null : `现货净买 ${fmtBtc(spot_net_btc, { signed: true })} BTC`,
    oi_chg_pct === null ? null : `持仓量 ${fmtPct(oi_chg_pct)}`,
    liq_long_usd_m === null || liq_short_usd_m === null
      ? null
      : `强平 多 ${fmtUsdM(liq_long_usd_m)} / 空 ${fmtUsdM(liq_short_usd_m)}`,
    funding_pctile === null ? null : `费率分位 ${funding_pctile.toFixed(0)}%`,
  ];
  return items.filter((item) => item !== null);
}

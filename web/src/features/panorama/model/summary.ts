import type { Candle, PanoramaView, PanoramaViewId } from "../../../contract/index.ts";
import { DASH, fmtDateTime, fmtPct, fmtPrice, fmtUsdM } from "../../../lib/format.ts";
import { fmtBtc, fmtLevel } from "../../../lib/formatMarket.ts";
import { colToMs } from "../geometry/viewport.ts";
import { candleAt } from "./candles.ts";
import { ENTRY_BASIS, entryText } from "./entry.ts";
import { HEAT_BASIS, HEAT_NAME, columnLabel } from "./describe.ts";
import { heatCells } from "./heat.ts";
import type { HeatCell, HeatKind } from "./heat.ts";

/** 图的文字替代：几句摘要（读屏描述）与逐列数据表。纯函数，只复述数据，不下结论。 */

export const VIEW_NAME: Readonly<Record<PanoramaViewId, string>> = {
  "1h": "近 1 小时",
  "4h": "近 4 小时",
  "12h": "近 12 小时",
  "24h": "近 24 小时",
  "72h": "近 72 小时",
  "7d": "近 7 天",
};

const MINUTE_MS = 60_000;
const HOUR_MIN = 60;

export function columnWidthText(colMs: number): string {
  const minutes = colMs / MINUTE_MS;
  return minutes >= HOUR_MIN && minutes % HOUR_MIN === 0 ? `${minutes / HOUR_MIN} 小时` : `${minutes} 分钟`;
}

const DAY_H = 24;
/** 不到这么多天的窗口按小时说。 */
const MIN_DAYS = 4;

/** 「近 72h」「近 30 天」。 */
export function windowText(hours: number): string {
  const days = hours / DAY_H;
  return Number.isInteger(days) && days >= MIN_DAYS ? `近 ${days} 天` : `近 ${hours}h`;
}

type Series = readonly (number | null)[];

/** 有值的各列之和；一个值都没有时为 null（不是 0）。 */
function total(series: Series): number | null {
  const known = series.filter((value): value is number => value !== null);
  return known.length === 0 ? null : known.reduce((sum, value) => sum + value, 0);
}

function priceText(view: PanoramaView): string {
  const first = view.candles[0];
  const last = view.candles.at(-1);
  if (first === undefined || last === undefined) return "这段时间没有 K 线数据。";
  const high = Math.max(...view.candles.map((candle) => candle[2]));
  const low = Math.min(...view.candles.map((candle) => candle[3]));
  const change = fmtPct((last[4] / first[1] - 1) * 100);
  return `开 ${fmtPrice(first[1])}，收 ${fmtPrice(last[4])}（${change}），最高 ${fmtPrice(high)}，最低 ${fmtPrice(low)}。`;
}

/** 未收盘的那一列按快照说，不跟着实时价每秒改一遍。 */
function liveText({ live_candle: live }: PanoramaView): string {
  if (live === null) return "";
  const [openMs, open, high, low, close] = live;
  return `${fmtDateTime(openMs)} 起的一列还没收盘：开 ${fmtPrice(open)}，最新 ${fmtPrice(close)}，最高 ${fmtPrice(high)}，最低 ${fmtPrice(low)}。`;
}

/** 旧快照没带这项统计时不提；知道为什么没有就说出原因。 */
function entrySummary(view: PanoramaView): string {
  if (view.hl_entry === null && view.hl_entry_gap === null) return "";
  return `HL 加仓（${ENTRY_BASIS}）：${entryText(view)}。`;
}

function oiText(series: Series): string {
  const known = series.filter((value): value is number => value !== null);
  const first = known[0];
  const last = known.at(-1);
  if (first === undefined || last === undefined || first === 0) return "这个视图没有 OI 数据";
  return `三所 OI 由 ${fmtBtc(first)} 变为 ${fmtBtc(last)} BTC（${fmtPct((last / first - 1) * 100)}）`;
}

function flowText(view: PanoramaView): string {
  const { lanes } = view;
  const net = total(lanes.cvd_btc);
  const bound = lanes.liq_lower_bound === true ? "不少于 " : "";
  const liq = (series: Series): string => {
    const sum = total(series);
    return sum === null ? "没有数据" : `${bound}${fmtUsdM(sum)}`;
  };
  const netText = net === null ? "没有主动买卖数据" : `主动净量合计 ${fmtBtc(net, { signed: true })} BTC`;
  return `${netText}；${oiText(lanes.oi_btc)}；币安+Bybit 多头被强平 ${liq(lanes.liq_long_usd_m)}，空头被强平 ${liq(lanes.liq_short_usd_m)}。`;
}

/** 一格的总量，用来找量最大的单元。 */
function magnitude(cell: HeatCell, kind: HeatKind): number {
  const parts = kind === "big" ? cell.values.slice(0, 2) : cell.values;
  return parts.reduce((sum, value) => sum + Math.abs(value), 0);
}

export function heatText(view: PanoramaView, kind: HeatKind | null): string {
  if (kind === null) return "足迹热图已关闭。";
  const basis = HEAT_BASIS[kind] === "measured" ? "实测" : "推断";
  const cells = heatCells(view, kind);
  if (cells === null) return `${HEAT_NAME[kind]}（${basis}）在这个视图没有数据。`;
  const top = cells.reduce<HeatCell | null>(
    (best, cell) => (best === null || magnitude(cell, kind) > magnitude(best, kind) ? cell : best),
    null,
  );
  if (top === null) return `${HEAT_NAME[kind]}（${basis}）在这段时间没有量。`;
  const where = `${columnLabel(view, top.col)}、价位 ${fmtLevel(top.px)} – ${fmtLevel(top.px + view.bin_usd)}`;
  return `${HEAT_NAME[kind]}（${basis}）量最大的单元在 ${where}，合计 ${fmtBtc(magnitude(top, kind))} BTC。`;
}

/** 图的完整文字描述。 */
export function summarize(symbol: string, venue: string, view: PanoramaView, kind: HeatKind | null): string {
  const end = view.start_ms + view.cols * view.col_ms;
  return [
    `${symbol} ${VIEW_NAME[view.id]}全景：${fmtDateTime(view.start_ms)} 至 ${fmtDateTime(end)}，`,
    `每列 ${columnWidthText(view.col_ms)}，价格桶 ${fmtLevel(view.bin_usd)} 美元，K 线来自 ${venue}。`,
    priceText(view),
    liveText(view),
    flowText(view),
    entrySummary(view),
    heatText(view, kind),
  ].join("");
}

export interface TableRow {
  readonly key: number;
  /** 依次对应 TABLE_COLUMNS。 */
  readonly cells: readonly string[];
}

export const TABLE_COLUMNS = [
  "时间",
  "开",
  "高",
  "低",
  "收",
  "主动净量 BTC",
  "三所 OI BTC",
  "多头强平（币安+Bybit）",
  "空头强平（币安+Bybit）",
] as const;

function priceCells(candle: Candle | null): readonly string[] {
  return candle === null ? [DASH, DASH, DASH, DASH] : candle.slice(1, 5).map((value) => fmtPrice(value));
}

function liveRow({ live_candle: live }: PanoramaView): readonly TableRow[] {
  if (live === null) return [];
  return [{ key: live[0], cells: [`${fmtDateTime(live[0])}（未收盘）`, ...priceCells(live), DASH, DASH, DASH, DASH] }];
}

/** 逐列数据，最新在前；还没收盘的那一列按快照放在最前。缺的一律显示「—」。 */
export function tableRows(view: PanoramaView): readonly TableRow[] {
  const { lanes } = view;
  const settled = Array.from({ length: view.cols }, (_, index) => {
    const col = view.cols - 1 - index;
    return {
      key: colToMs(col, view),
      cells: [
        fmtDateTime(colToMs(col, view)),
        ...priceCells(candleAt(view, col)),
        fmtBtc(lanes.cvd_btc[col], { signed: true }),
        fmtBtc(lanes.oi_btc[col]),
        fmtUsdM(lanes.liq_long_usd_m[col]),
        fmtUsdM(lanes.liq_short_usd_m[col]),
      ],
    };
  });
  return [...liveRow(view), ...settled];
}

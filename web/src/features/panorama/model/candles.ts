import type { Candle, PanoramaView } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { colToX, priceToY } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";
import { mergeCount } from "./heat.ts";

/** 一根 K 线在屏幕上的几何。涨跌用实心 / 空心区分，不单靠颜色。 */
export interface CandleMark {
  /** 影线的 x（中心）。 */
  readonly cx: number;
  readonly x: number;
  readonly width: number;
  readonly highY: number;
  readonly lowY: number;
  readonly bodyY: number;
  readonly bodyH: number;
  readonly up: boolean;
}

/** 把相邻 n 列的 K 线并成一根（开取首、收取末、高低取极值、量相加）；n = 1 原样返回。 */
export function mergeCandles(
  candles: readonly Candle[],
  n: number,
  view: Pick<PanoramaView, "start_ms" | "col_ms">,
): readonly Candle[] {
  if (n <= 1) return candles;
  const size = n * view.col_ms;
  const groups = new Map<number, Candle>();
  for (const [openMs, open, high, low, close, vol] of candles) {
    const start = view.start_ms + Math.floor((openMs - view.start_ms) / size) * size;
    const old = groups.get(start);
    groups.set(
      start,
      old === undefined
        ? [start, open, high, low, close, vol]
        : [start, old[1], Math.max(old[2], high), Math.min(old[3], low), close, old[5] + vol],
    );
  }
  return [...groups.values()];
}

export interface CandleGeometry {
  readonly window: Span;
  readonly domain: Span;
  readonly rect: Rect;
}

type CandleView = Pick<PanoramaView, "start_ms" | "col_ms" | "candles">;

/** 可见的 K 线；列宽太小时先合并相邻列。 */
export function candleMarks(view: CandleView, geo: CandleGeometry): readonly CandleMark[] {
  const { minColPx, bodyShare, minBodyPx } = PANORAMA_CONFIG.candle;
  const { window, domain, rect } = geo;
  const n = mergeCount(rect.width / (window.hi - window.lo), minColPx);
  const y = (price: number): number => priceToY(price, domain, rect);
  return mergeCandles(view.candles, n, view).flatMap(([openMs, open, high, low, close]) => {
    const col = (openMs - view.start_ms) / view.col_ms;
    if (col + n <= window.lo || col >= window.hi) return [];
    const x0 = colToX(col, window, rect);
    const x1 = colToX(col + n, window, rect);
    const width = Math.max(1, Math.round((x1 - x0) * bodyShare));
    const cx = Math.round((x0 + x1) / 2) + 0.5;
    const bodyY = y(Math.max(open, close));
    return [
      {
        cx,
        x: Math.round(cx - width / 2),
        width,
        highY: y(high),
        lowY: y(low),
        bodyY,
        bodyH: Math.max(minBodyPx, y(Math.min(open, close)) - bodyY),
        up: close >= open,
      },
    ];
  });
}

/** 某一列的 K 线；这一列没有数据为 null。 */
export function candleAt(view: CandleView, col: number): Candle | null {
  const openMs = view.start_ms + col * view.col_ms;
  return view.candles.find((candle) => candle[0] === openMs) ?? null;
}

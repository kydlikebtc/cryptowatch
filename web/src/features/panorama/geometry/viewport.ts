import type { PanoramaView, PanoramaViewId } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { clamp } from "./scale.ts";
import type { Span } from "./scale.ts";

/**
 * 视口：时间轴上看到哪几列（可为小数）、价格轴是自适应还是手动。纯数据 + 纯函数。
 * 记下 startMs / colMs 是为了在新一轮数据到来（网格整体右移几列）时仍停在原来的时刻上。
 */
export interface Viewport {
  readonly viewId: PanoramaViewId;
  readonly startMs: number;
  readonly colMs: number;
  /** 时间轴的列数，见 `axisCols`。 */
  readonly cols: number;
  /** 可见列范围 [x0, x1)。 */
  readonly x0: number;
  readonly x1: number;
  /** 手动设定的价格范围；null = 随可见 K 线自适应。 */
  readonly price: Span | null;
}

type ViewGrid = Pick<PanoramaView, "id" | "start_ms" | "col_ms" | "cols" | "live_candle">;

/** 时间轴的列数：已走完的 `cols` 列，有未收盘的 K 线时右边再多一列给它。 */
export function axisCols(view: Pick<PanoramaView, "cols" | "live_candle">): number {
  return view.cols + (view.live_candle === null ? 0 : 1);
}

export function initialViewport(view: ViewGrid): Viewport {
  return {
    viewId: view.id,
    startMs: view.start_ms,
    colMs: view.col_ms,
    cols: axisCols(view),
    x0: 0,
    x1: axisCols(view),
    price: null,
  };
}

export function windowOf(vp: Viewport): Span {
  return { lo: vp.x0, hi: vp.x1 };
}

/** 时间轴已经缩到头：全部列都在视野里。 */
export function isFullyZoomedOut(vp: Viewport): boolean {
  return vp.x0 === 0 && vp.x1 === vp.cols;
}

export function isDefaultViewport(vp: Viewport): boolean {
  return vp.price === null && isFullyZoomedOut(vp);
}

/** 把窗口移进 [0, cols]，宽度不变。 */
function fit(vp: Viewport, x0: number, width: number): Viewport {
  const start = clamp(x0, 0, vp.cols - width);
  return { ...vp, x0: start, x1: start + width };
}

/** 以 anchor 列为不动点缩放时间轴；factor > 1 放大（看到的列变少）。 */
export function zoomTime(vp: Viewport, factor: number, anchor: number): Viewport {
  if (!Number.isFinite(factor) || factor <= 0) return vp;
  const width = vp.x1 - vp.x0;
  const minCols = Math.min(PANORAMA_CONFIG.zoom.minCols, vp.cols);
  const next = clamp(width / factor, minCols, vp.cols);
  if (next === width) return vp;
  const share = clamp((anchor - vp.x0) / width, 0, 1);
  return fit(vp, vp.x0 + share * (width - next), next);
}

/** 平移时间轴；正数看更晚的列。到头就停，不回弹。 */
export function panTime(vp: Viewport, deltaCols: number): Viewport {
  const width = vp.x1 - vp.x0;
  const next = fit(vp, vp.x0 + deltaCols, width);
  return next.x0 === vp.x0 ? vp : next;
}

/** 让某一列完整可见（键盘移动光标时用）。 */
export function revealCol(vp: Viewport, col: number): Viewport {
  if (col < vp.x0) return panTime(vp, col - vp.x0);
  if (col + 1 > vp.x1) return panTime(vp, col + 1 - vp.x1);
  return vp;
}

/** 手动价格范围的合法宽度：不窄于半个桶，不宽于中间价的一定比例；下沿不越过 0。 */
function sanePrice(span: Span, binUsd: number): Span {
  const { minSpanBins, maxSpanPct } = PANORAMA_CONFIG.price;
  const mid = Math.max((span.lo + span.hi) / 2, binUsd);
  const width = clamp(span.hi - span.lo, binUsd * minSpanBins, (mid * maxSpanPct) / 100);
  const lo = Math.max(0, mid - width / 2);
  return { lo, hi: lo + width };
}

/** 以 anchor 价格为不动点拉伸价格轴；factor > 1 放大。current 是当前实际画出的范围。 */
export function stretchPrice(vp: Viewport, current: Span, factor: number, anchor: number, binUsd: number): Viewport {
  if (!Number.isFinite(factor) || factor <= 0) return vp;
  const lo = anchor - (anchor - current.lo) / factor;
  const hi = anchor + (current.hi - anchor) / factor;
  return { ...vp, price: sanePrice({ lo, hi }, binUsd) };
}

/** 上下平移价格轴。只在手动模式下有意义：自适应时范围跟着 K 线走，要先用 `pinPrice` 转成手动。 */
export function panPrice(vp: Viewport, deltaPrice: number): Viewport {
  if (vp.price === null || deltaPrice === 0) return vp;
  const lo = Math.max(0, vp.price.lo + deltaPrice);
  return { ...vp, price: { lo, hi: lo + (vp.price.hi - vp.price.lo) } };
}

/** 自适应转手动：价格轴停在当前实际画出的范围，画面不跳。已经是手动的原样返回。 */
export function pinPrice(vp: Viewport, current: Span): Viewport {
  return vp.price === null ? { ...vp, price: current } : vp;
}

/** 以 center 为中心、上下各 pct% 的固定价格范围。 */
export function presetPrice(vp: Viewport, center: number, pct: number): Viewport {
  const half = (center * pct) / 100;
  return { ...vp, price: { lo: center - half, hi: center + half } };
}

/**
 * 把旧视口对到新一轮数据上：换了视图就复位；同一视图里原来贴着最新一列的继续贴着，
 * 正在看历史的停在原来的时刻（网格右移后落到更小的列号），移出数据范围的部分收回来。
 * 未收盘的那一列会在跨过列边界后消失、一两分钟后再出现，列数差一不算换了网格。
 */
export function rebaseViewport(vp: Viewport | null, view: ViewGrid): Viewport {
  if (vp === null) return initialViewport(view);
  const cols = axisCols(view);
  if (vp.viewId !== view.id || vp.colMs !== view.col_ms || Math.abs(vp.cols - cols) > 1) return initialViewport(view);
  if (vp.startMs === view.start_ms && vp.cols === cols) return vp;
  const moved = { ...vp, startMs: view.start_ms, cols };
  if (isFullyZoomedOut(vp)) return { ...moved, x1: cols };
  if (vp.x1 >= vp.cols) {
    const width = Math.min(vp.x1 - vp.x0, cols);
    return fit(moved, cols - width, width);
  }
  const shift = (view.start_ms - vp.startMs) / view.col_ms;
  return fit(moved, vp.x0 - shift, vp.x1 - vp.x0);
}

type PriceView = Pick<PanoramaView, "candles" | "live_candle" | "start_ms" | "col_ms" | "bin_usd">;

/**
 * 可见列里 K 线的高低点，含快照里未收盘的那一根；窗口里没有 K 线则取整个视图的，
 * 一根已收盘的都没有则为 null。实时价冲出范围不会撑开价格轴：撑开就要整图重绘，等下一份快照再调整。
 */
function candleRange(view: PriceView, window: Span): Span | null {
  if (view.candles.length === 0) return null;
  const candles = view.live_candle === null ? view.candles : [...view.candles, view.live_candle];
  const rangeOf = (from: number, to: number): Span | null => {
    let lo = Number.POSITIVE_INFINITY;
    let hi = Number.NEGATIVE_INFINITY;
    for (const [openMs, , high, low] of candles) {
      const col = (openMs - view.start_ms) / view.col_ms;
      if (col + 1 <= from || col >= to) continue;
      lo = Math.min(lo, low);
      hi = Math.max(hi, high);
    }
    return lo <= hi ? { lo, hi } : null;
  };
  return rangeOf(window.lo, window.hi) ?? rangeOf(Number.NEGATIVE_INFINITY, Number.POSITIVE_INFINITY);
}

/** 自适应价格范围：可见 K 线的高低点加留白，并至少覆盖若干个价格桶。没有 K 线为 null。 */
export function autoPriceDomain(view: PriceView, window: Span): Span | null {
  const range = candleRange(view, window);
  if (range === null) return null;
  const { padShare, minBins } = PANORAMA_CONFIG.price;
  const width = Math.max((range.hi - range.lo) * (1 + padShare * 2), view.bin_usd * minBins);
  const mid = (range.lo + range.hi) / 2;
  const lo = Math.max(0, mid - width / 2);
  return { lo, hi: lo + width };
}

/** 实际要画的价格范围；既没有手动范围、又没有 K 线时为 null。 */
export function priceDomain(vp: Viewport, view: PriceView): Span | null {
  return vp.price ?? autoPriceDomain(view, windowOf(vp));
}

/** 时刻 → 列（小数）。 */
export function msToCol(ms: number, view: Pick<PanoramaView, "start_ms" | "col_ms">): number {
  return (ms - view.start_ms) / view.col_ms;
}

export function colToMs(col: number, view: Pick<PanoramaView, "start_ms" | "col_ms">): number {
  return view.start_ms + col * view.col_ms;
}

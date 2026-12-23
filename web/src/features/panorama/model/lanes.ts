import type { PanoramaLanes } from "../../../contract/index.ts";
import { colToX } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";

/** 下方三条时间泳道的几何（纯函数）。缺数据的列一律断开，不补 0、不连线。 */

export interface LaneBar extends Rect {
  readonly tone: "up" | "down";
}

export interface LanePoint {
  readonly x: number;
  readonly y: number;
}

/** 一段连续有数据的折线。 */
export type LaneSegment = readonly LanePoint[];

export interface LaneChart {
  readonly bars: readonly LaneBar[];
  readonly segments: readonly LaneSegment[];
  /** 零线的 y；窗口内没有跨过零、或零没有含义时为 null。 */
  readonly zeroY: number | null;
  /** 当前窗口的纵向范围（标注用）；窗口内没有任何数据为 null。 */
  readonly range: Span | null;
  /** 画柱的泳道里没有数据的时段：0 与缺数据都没有柱子，要另外标出来。折线断开已经能看出来，为空。 */
  readonly gaps: readonly Rect[];
}

const EMPTY: LaneChart = { bars: [], segments: [], zeroY: null, range: null, gaps: [] };
/** 泳道上下各留一点，线不贴边。 */
const PAD = 3;

type Series = readonly (number | null)[];

/** 窗口碰到的列下标 [from, to)。 */
function visibleCols(window: Span, length: number): readonly number[] {
  const from = Math.max(0, Math.floor(window.lo));
  const to = Math.min(length, Math.ceil(window.hi));
  return Array.from({ length: Math.max(0, to - from) }, (_, index) => from + index);
}

function rangeOf(values: readonly (number | null | undefined)[]): Span | null {
  const known = values.filter((value): value is number => typeof value === "number");
  if (known.length === 0) return null;
  return { lo: Math.min(...known), hi: Math.max(...known) };
}

function yScale(range: Span, rect: Rect): (value: number) => number {
  const inner = rect.height - PAD * 2;
  const span = range.hi - range.lo;
  return (value) => rect.y + PAD + (span === 0 ? inner / 2 : (1 - (value - range.lo) / span) * inner);
}

/** 按列把有值的点连起来，遇到缺列就断开。 */
function segmentsOf(cols: readonly number[], series: Series, xOf: (col: number) => number, yOf: (v: number) => number) {
  const segments: LanePoint[][] = [];
  let open = false;
  for (const col of cols) {
    const value = series[col];
    if (typeof value !== "number") {
      open = false;
      continue;
    }
    const point = { x: xOf(col), y: yOf(value) };
    if (open) segments.at(-1)?.push(point);
    else segments.push([point]);
    open = true;
  }
  return segments;
}

function centerX(window: Span, rect: Rect): (col: number) => number {
  return (col) => colToX(col + 0.5, window, rect);
}

/** 从视图第一列起的累计净量；缺列为 null，后面接着之前的累计值继续。 */
export function cumulative(series: Series): Series {
  let sum = 0;
  return series.map((value) => {
    if (value === null) return null;
    sum += value;
    return sum;
  });
}

function barWidth(window: Span, rect: Rect): number {
  const col = rect.width / (window.hi - window.lo);
  return Math.max(1, col >= 4 ? col - 1 : col);
}

/** 柱子裁到泳道范围内：窗口边上只露出一部分的列不会画到泳道外面。 */
function clipped(bar: LaneBar, rect: Rect): LaneBar | null {
  const x = Math.max(rect.x, bar.x);
  const right = Math.min(rect.x + rect.width, bar.x + bar.width);
  return right > x ? { ...bar, x, width: right - x } : null;
}

/** CVD 泳道：从视图起点累计的主动净量折线。每列的净量只在明细里给，不叠画第二种比例。 */
export function cvdLane(lanes: PanoramaLanes, window: Span, rect: Rect): LaneChart {
  const cols = visibleCols(window, lanes.cvd_btc.length);
  const total = cumulative(lanes.cvd_btc);
  const range = rangeOf(cols.map((col) => total[col]));
  if (range === null) return EMPTY;
  const yOf = yScale(range, rect);
  const crossesZero = range.lo < 0 && range.hi > 0;
  return {
    bars: [],
    segments: segmentsOf(cols, total, centerX(window, rect), yOf),
    zeroY: crossesZero ? yOf(0) : null,
    range,
    gaps: [],
  };
}

/** OI 泳道：列末三所合计的折线，纵轴按窗口内高低点铺满（看变化，不看绝对高度）。 */
export function oiLane(lanes: PanoramaLanes, window: Span, rect: Rect): LaneChart {
  const cols = visibleCols(window, lanes.oi_btc.length);
  const range = rangeOf(cols.map((col) => lanes.oi_btc[col]));
  if (range === null) return EMPTY;
  const segments = segmentsOf(cols, lanes.oi_btc, centerX(window, rect), yScale(range, rect));
  return { bars: [], segments, zeroY: null, range, gaps: [] };
}

/** 没有数据的列并成一段一段，裁到泳道范围内。 */
function gapsOf(cols: readonly number[], isMissing: (col: number) => boolean, window: Span, rect: Rect): readonly Rect[] {
  const runs: { readonly from: number; readonly to: number }[] = [];
  for (const col of cols.filter(isMissing)) {
    const last = runs.at(-1);
    if (last?.to === col) runs[runs.length - 1] = { from: last.from, to: col + 1 };
    else runs.push({ from: col, to: col + 1 });
  }
  return runs.map(({ from, to }) => {
    const left = Math.max(rect.x, colToX(from, window, rect));
    const right = Math.min(rect.x + rect.width, colToX(to, window, rect));
    return { x: left, y: rect.y, width: right - left, height: rect.height };
  });
}

/** 强平泳道：空头被强平（推升价格的一侧）、多头被强平向下，共用一个比例。 */
export function flowLane(lanes: PanoramaLanes, window: Span, rect: Rect): LaneChart {
  const cols = visibleCols(window, lanes.liq_long_usd_m.length);
  const known = [...cols.map((col) => lanes.liq_long_usd_m[col]), ...cols.map((col) => lanes.liq_short_usd_m[col])];
  const range = rangeOf(known);
  if (range === null) return EMPTY;
  const mid = rect.y + rect.height / 2;
  const width = barWidth(window, rect);
  const xOf = centerX(window, rect);
  const bar = (col: number, value: number | null | undefined, short: boolean): LaneBar[] => {
    if (typeof value !== "number" || value === 0 || range.hi === 0) return [];
    const height = Math.max(1, (value / range.hi) * (rect.height / 2 - PAD));
    const tone = short ? "up" : "down";
    const placed = clipped({ x: xOf(col) - width / 2, y: short ? mid - height : mid, width, height, tone }, rect);
    return placed === null ? [] : [placed];
  };
  const bars = cols.flatMap((col) => [
    ...bar(col, lanes.liq_short_usd_m[col], true),
    ...bar(col, lanes.liq_long_usd_m[col], false),
  ]);
  const isMissing = (col: number): boolean =>
    typeof lanes.liq_long_usd_m[col] !== "number" || typeof lanes.liq_short_usd_m[col] !== "number";
  return { bars, segments: [], zeroY: mid, range, gaps: gapsOf(cols, isMissing, window, rect) };
}

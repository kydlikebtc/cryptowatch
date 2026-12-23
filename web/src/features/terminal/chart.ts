import type { GexPoint } from "../../contract/index.ts";

/** 自绘 SVG 图表的几何计算（纯函数）。坐标系与 SVG 一致：原点在左上，y 向下。 */

export interface ChartBox {
  readonly width: number;
  readonly height: number;
  readonly padX: number;
  readonly padY: number;
}

export interface LineChart {
  /** SVG path 的 d 属性。 */
  readonly path: string;
  readonly min: number;
  readonly max: number;
  /** 任意值对应的 y（超出数据范围时夹到画布边缘），用来画参考线。 */
  readonly yOf: (value: number) => number;
  readonly last: { readonly x: number; readonly y: number };
}

function round(value: number): number {
  return Math.round(value * 100) / 100;
}

/** 折线：横向等距，纵向按数据的最小最大值铺满（留出 padY）。少于两个点返回 null。 */
export function lineChart(values: readonly number[], box: ChartBox): LineChart | null {
  if (values.length < 2) return null;
  const min = Math.min(...values);
  const max = Math.max(...values);
  const innerW = box.width - box.padX * 2;
  const innerH = box.height - box.padY * 2;
  const top = box.padY;
  const bottom = box.padY + innerH;
  const yOf = (value: number): number => {
    if (max === min) return round(top + innerH / 2);
    const y = bottom - ((value - min) / (max - min)) * innerH;
    return round(Math.min(bottom, Math.max(top, y)));
  };
  const xOf = (index: number): number => round(box.padX + (index / (values.length - 1)) * innerW);
  const path = values.map((value, index) => `${index === 0 ? "M" : "L"}${xOf(index)},${yOf(value)}`).join(" ");
  const lastValue = values[values.length - 1] ?? min;
  return { path, min, max, yOf, last: { x: xOf(values.length - 1), y: yOf(lastValue) } };
}

export interface GexBar {
  readonly strike: number;
  readonly gexM: number;
  readonly positive: boolean;
  readonly x: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
  /** 柱中心的 x，用来放刻度文字。 */
  readonly cx: number;
}

export interface GexChart {
  readonly bars: readonly GexBar[];
  readonly zeroY: number;
  /** 价位对应的 x：在相邻行权价的柱中心之间线性插值；超出行权价范围返回 null。 */
  readonly xOf: (price: number | null) => number | null;
}

/** 柱宽占每格宽度的比例。 */
const BAR_FILL = 0.72;

function interpolateX(profile: readonly GexPoint[], centers: readonly number[], price: number | null): number | null {
  if (price === null) return null;
  for (let i = 0; i < profile.length; i += 1) {
    const here = profile[i];
    const next = profile[i + 1];
    const cx = centers[i];
    if (here === undefined || cx === undefined) return null;
    if (price === here.strike) return cx;
    const nextCx = centers[i + 1];
    if (next === undefined || nextCx === undefined) return null;
    if (price > here.strike && price < next.strike) {
      return round(cx + ((price - here.strike) / (next.strike - here.strike)) * (nextCx - cx));
    }
  }
  return null;
}

/**
 * 按行权价的 GEX 柱图：横轴按行权价顺序等宽排列（行权价间距不均匀，等宽更易读），
 * 纵轴正负共用一个比例，零轴位置由正负最大值决定。
 */
export function gexChart(profile: readonly GexPoint[], box: ChartBox): GexChart | null {
  if (profile.length === 0) return null;
  const innerW = box.width - box.padX * 2;
  const innerH = box.height - box.padY * 2;
  const top = Math.max(0, ...profile.map((point) => point.gex_m));
  const bottom = Math.min(0, ...profile.map((point) => point.gex_m));
  const range = top - bottom;
  const scale = range === 0 ? 0 : innerH / range;
  const zeroY = round(box.padY + (range === 0 ? innerH / 2 : top * scale));
  const slot = innerW / profile.length;
  const centers = profile.map((_, index) => round(box.padX + slot * (index + 0.5)));
  const bars = profile.map((point, index): GexBar => {
    const height = round(Math.abs(point.gex_m) * scale);
    const positive = point.gex_m >= 0;
    const cx = centers[index] ?? 0;
    return {
      strike: point.strike,
      gexM: point.gex_m,
      positive,
      x: round(cx - (slot * BAR_FILL) / 2),
      y: positive ? round(zeroY - height) : zeroY,
      width: round(slot * BAR_FILL),
      height,
      cx,
    };
  });
  return { bars, zeroY, xOf: (price) => interpolateX(profile, centers, price) };
}

/** 从 count 个位置里最多挑 max 个做刻度：等距抽取，保留首尾。 */
export function pickTicks(count: number, max: number): readonly number[] {
  if (count <= 0 || max <= 0) return [];
  if (count <= max) return Array.from({ length: count }, (_, index) => index);
  if (max === 1) return [0];
  return Array.from({ length: max }, (_, index) => Math.round((index * (count - 1)) / (max - 1)));
}

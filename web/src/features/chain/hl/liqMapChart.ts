import type { LiqMap, LiqMapBin, PositionSide } from "../../../contract/index.ts";
import { binUsdM } from "./hlModel.ts";

/** 清算地图的几何计算（纯函数）。纵轴是价格、向上为高；横轴是待清算名义额。 */

export interface LiqMapOptions {
  readonly labelsPerSide: number;
  readonly ticks: number;
  readonly box: {
    readonly width: number;
    readonly height: number;
    readonly left: number;
    readonly right: number;
    readonly top: number;
    readonly bottom: number;
  };
  readonly labelGap: number;
  readonly minBarHeight: number;
}

export interface LiqMapBar {
  readonly bin: LiqMapBin;
  /** 这一档里名义额较大的一侧（服务端已丢弃落在错误一侧的，正常只有一侧）。 */
  readonly side: PositionSide;
  readonly usdM: number;
  readonly y: number;
  readonly width: number;
  readonly height: number;
  /** 是否在条的末端直接标金额。 */
  readonly labelled: boolean;
}

export interface LiqMapChart {
  readonly bars: readonly LiqMapBar[];
  readonly priceY: number | null;
  /** 计入清算磁力的价格范围。 */
  readonly magnetZone: { readonly y0: number; readonly y1: number } | null;
  readonly ticks: readonly { readonly price: number; readonly y: number }[];
}

/** 刻度步长的候选尾数：1 / 2 / 2.5 / 5 / 10 × 10ⁿ。 */
const NICE_STEPS = [1, 2, 2.5, 5, 10] as const;
/** 相邻两档之间留出的空隙（SVG 用户单位）。 */
const BAR_GAP = 0.5;

function round(value: number): number {
  return Math.round(value * 100) / 100;
}

/** [lo, hi] 内的整数刻度，个数大约为 count。 */
export function priceTicks(lo: number, hi: number, count: number): readonly number[] {
  if (!(hi > lo) || count <= 0) return [];
  const raw = (hi - lo) / count;
  const base = 10 ** Math.floor(Math.log10(raw));
  const step = (NICE_STEPS.find((nice) => nice * base >= raw * 0.9) ?? 10) * base;
  const first = Math.ceil(lo / step);
  const last = Math.floor(hi / step);
  return Array.from({ length: Math.max(0, last - first + 1) }, (_, index) => (first + index) * step);
}

function dominant(bin: LiqMapBin): PositionSide {
  return bin.short_usd_m > bin.long_usd_m ? "short" : "long";
}

type RawBar = Omit<LiqMapBar, "labelled">;

function centerOf(bar: RawBar): number {
  return bar.y + bar.height / 2;
}

/** 从金额最大的开始挑标注：每侧有上限，彼此以及和现价标签之间都要留够距离。 */
function pickLabels(bars: readonly RawBar[], priceY: number | null, options: LiqMapOptions): ReadonlySet<number> {
  const taken: number[] = priceY === null ? [] : [priceY];
  const perSide = { long: 0, short: 0 };
  const picked = new Set<number>();
  for (const bar of [...bars].sort((a, b) => b.usdM - a.usdM)) {
    if (perSide[bar.side] >= options.labelsPerSide) continue;
    const center = centerOf(bar);
    if (taken.some((y) => Math.abs(y - center) < options.labelGap)) continue;
    taken.push(center);
    perSide[bar.side] += 1;
    picked.add(bar.bin.px);
  }
  return picked;
}

function magnetZone(map: LiqMap, price: number | null, yOf: (price: number) => number): LiqMapChart["magnetZone"] {
  if (map.magnet === null || price === null) return null;
  const span = (price * map.magnet.range_pct) / 100;
  return { y0: yOf(price + span), y1: yOf(price - span) };
}

/** 清算地图：没有任何一档时返回 null。 */
export function liqMapChart(map: LiqMap, price: number | null, options: LiqMapOptions): LiqMapChart | null {
  if (map.bins.length === 0) return null;
  const { box } = options;
  const edges = map.bins.flatMap((bin) => [bin.px, bin.px + map.bin_usd]);
  const domain = price === null ? edges : [...edges, price];
  const lo = Math.min(...domain);
  const hi = Math.max(...domain);
  const innerH = box.height - box.top - box.bottom;
  const innerW = box.width - box.left - box.right;
  const yOf = (value: number): number => {
    const clamped = Math.min(hi, Math.max(lo, value));
    return round(box.top + ((hi - clamped) / (hi - lo)) * innerH);
  };
  const maxUsd = Math.max(...map.bins.map((bin) => binUsdM(bin, dominant(bin))));
  const slot = (map.bin_usd / (hi - lo)) * innerH;
  const height = round(Math.max(options.minBarHeight, slot - BAR_GAP));
  const raw = map.bins.map((bin): RawBar => {
    const side = dominant(bin);
    const usdM = binUsdM(bin, side);
    const top = yOf(bin.px + map.bin_usd);
    // 多头档靠下沿贴齐、空头档靠上沿贴齐：条有最小厚度时也不会越过现价线
    const y = side === "long" ? Math.min(top, box.height - height) : Math.max(0, round(yOf(bin.px) - height));
    return { bin, side, usdM, y, height, width: maxUsd === 0 ? 0 : round((usdM / maxUsd) * innerW) };
  });
  const priceY = price === null ? null : yOf(price);
  const labels = pickLabels(raw, priceY, options);
  return {
    bars: raw.map((bar) => ({ ...bar, labelled: labels.has(bar.bin.px) })),
    priceY,
    magnetZone: magnetZone(map, price, yOf),
    ticks: priceTicks(lo, hi, options.ticks).map((tick) => ({ price: tick, y: yOf(tick) })),
  };
}

/** 画布上某个 y 对应的最近一档。 */
export function barAt(chart: LiqMapChart, y: number): LiqMapBar | null {
  const distance = (bar: LiqMapBar): number => Math.abs(centerOf(bar) - y);
  return chart.bars.reduce<LiqMapBar | null>(
    (best, bar) => (best === null || distance(bar) < distance(best) ? bar : best),
    null,
  );
}

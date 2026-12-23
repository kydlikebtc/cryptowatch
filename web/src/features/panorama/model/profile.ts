import type { CexPositionsBlock, CostBand, LiqMap, LiqProfile, VenueBatches } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { priceToY } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";

/**
 * 右侧剖面泳道的几何（纯函数）。
 * 清算带：左半为 HL 清算地图（实测，实心条）、右半为清算估算带（模型，斜纹条），并排不叠加。
 * 持仓带：左半为 HL 成本带（实测，多空对开）、右半为 CEX 批次成本区（估算，虚线框，每所一列）。
 */

export type Side = "long" | "short";

export interface ProfileBar extends Rect {
  readonly side: Side;
}

/** 一段价格的纵向位置；完全在视野外为 null，露出一部分的裁到泳道内。 */
function band(lo: number, hi: number, domain: Span, rect: Rect): { y: number; height: number } | null {
  if (hi <= domain.lo || lo >= domain.hi) return null;
  const top = priceToY(Math.min(hi, domain.hi), domain, rect);
  const bottom = priceToY(Math.max(lo, domain.lo), domain, rect);
  const raw = bottom - top;
  const gap = raw >= 4 ? 1 : 0;
  return { y: top, height: Math.max(PANORAMA_CONFIG.profile.minBarPx, raw - gap) };
}

/** 视野之外（上方 / 下方）的合计，标在泳道两端，避免「画面里没有」被误读成「没有」。 */
export interface OffView {
  readonly above: number;
  readonly below: number;
}

interface PxBin {
  readonly px: number;
  readonly long: number;
  readonly short: number;
}

function offView(bins: readonly PxBin[], binUsd: number, domain: Span): OffView {
  const sum = (list: readonly PxBin[]): number => list.reduce((acc, bin) => acc + bin.long + bin.short, 0);
  return {
    above: sum(bins.filter((bin) => bin.px >= domain.hi)),
    below: sum(bins.filter((bin) => bin.px + binUsd <= domain.lo)),
  };
}

export interface BinChart {
  readonly bars: readonly ProfileBar[];
  readonly off: OffView;
}

/** 按价位的横条：从左边缘起，先多头后空头首尾相接；比例以全部价位的最大值为满宽。 */
function binBars(bins: readonly PxBin[], binUsd: number, domain: Span, rect: Rect): BinChart {
  const peak = Math.max(0, ...bins.map((bin) => bin.long + bin.short));
  const bars = bins.flatMap((bin): ProfileBar[] => {
    const at = band(bin.px, bin.px + binUsd, domain, rect);
    if (at === null || peak === 0) return [];
    const longW = (bin.long / peak) * rect.width;
    const shortW = (bin.short / peak) * rect.width;
    const all: readonly ProfileBar[] = [
      { ...at, x: rect.x, width: longW, side: "long" },
      { ...at, x: rect.x + longW, width: shortW, side: "short" },
    ];
    return all.filter((bar) => bar.width > 0);
  });
  return { bars, off: offView(bins, binUsd, domain) };
}

export function liqMapBars(map: LiqMap, domain: Span, rect: Rect): BinChart {
  const bins = map.bins.map((bin) => ({ px: bin.px, long: bin.long_usd_m, short: bin.short_usd_m }));
  return binBars(bins, map.bin_usd, domain, rect);
}

/** 相邻价位的最小间隔即桶宽；少于两个价位时退回 fallback。 */
export function inferBin(pxs: readonly number[], fallback: number): number {
  const gaps = pxs.slice(1).map((px, index) => px - (pxs[index] ?? px));
  const positive = gaps.filter((gap) => gap > 0);
  return positive.length === 0 ? fallback : Math.min(...positive);
}

/** 契约里清算估算带的价位桶固定为 $250；只有一个价位、推不出桶宽时用它。 */
const LIQ_EST_BIN_USD = 250;

export function liqEstBinUsd(profile: LiqProfile): number {
  return inferBin(profile.bins.map((bin) => bin.px), LIQ_EST_BIN_USD);
}

/** 相对强度没有单位，视野外的合计没有意义，所以只给横条。 */
export function liqEstBars(profile: LiqProfile, domain: Span, rect: Rect): readonly ProfileBar[] {
  const bins = profile.bins.map((bin) => ({ px: bin.px, long: bin.long_rel, short: bin.short_rel }));
  return binBars(bins, liqEstBinUsd(profile), domain, rect).bars;
}

/** HL 成本带：中线左侧为空头、右侧为多头。 */
export function costBandBars(bands: readonly CostBand[], domain: Span, rect: Rect): BinChart {
  const peak = Math.max(0, ...bands.map((row) => Math.max(row.long_usd_m, row.short_usd_m)));
  const mid = rect.x + rect.width / 2;
  const bars = bands.flatMap((row): ProfileBar[] => {
    const at = band(row.lo, row.hi, domain, rect);
    if (at === null || peak === 0) return [];
    const longW = (row.long_usd_m / peak) * (rect.width / 2);
    const shortW = (row.short_usd_m / peak) * (rect.width / 2);
    const all: readonly ProfileBar[] = [
      { ...at, x: mid, width: longW, side: "long" },
      { ...at, x: mid - shortW, width: shortW, side: "short" },
    ];
    return all.filter((bar) => bar.width > 0);
  });
  const above = bands.filter((row) => row.lo >= domain.hi);
  const below = bands.filter((row) => row.hi <= domain.lo);
  const sum = (rows: readonly CostBand[]): number =>
    rows.reduce((acc, row) => acc + row.long_usd_m + row.short_usd_m, 0);
  return { bars, off: { above: sum(above), below: sum(below) } };
}

type Batch = VenueBatches["items"][number];

export interface BatchZone extends Rect {
  readonly id: string;
  readonly side: Batch["side"];
  readonly confidence: Batch["confidence"];
  /** 成本中值的 y；中值在视野外为 null。 */
  readonly midY: number | null;
}

/** 还在场的批次：已清场、已过期的不画。 */
export function liveBatches(venue: VenueBatches): readonly Batch[] {
  return venue.items.filter((item) => item.status !== "cleared" && item.status !== "expired");
}

/** CEX 批次成本区：每所一列，价格重叠的批次靠虚线框分辨。 */
export function batchZones(block: Pick<CexPositionsBlock, "batches">, domain: Span, rect: Rect): readonly BatchZone[] {
  const slot = rect.width / Math.max(1, block.batches.length);
  return block.batches.flatMap((venue, index) =>
    liveBatches(venue).flatMap((item): BatchZone[] => {
      const at = band(item.cost_lo, item.cost_hi, domain, rect);
      if (at === null) return [];
      const inView = item.cost_mid >= domain.lo && item.cost_mid <= domain.hi;
      return [
        {
          ...at,
          height: Math.max(3, at.height),
          x: rect.x + index * slot + 1,
          width: Math.max(1, slot - 2),
          id: item.id,
          side: item.side,
          confidence: item.confidence,
          midY: inView ? priceToY(item.cost_mid, domain, rect) : null,
        },
      ];
    }),
  );
}

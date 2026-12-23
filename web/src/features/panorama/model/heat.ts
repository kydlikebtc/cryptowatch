import type { PanoramaView } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { colToX, priceToY, quantile } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";

/**
 * 足迹热图（纯函数）：单元归一 → 过密时合并 → 定色阶 → 换算成要画的矩形。
 *
 * 编码不单靠颜色：
 * - 净量：买为正画上缘亮线，卖为负画下缘亮线；
 * - 四象限 / HL 大户：单元左半是多头、右半是空头；实心 = 开 / 加，空心 = 平 / 减。
 */

export type HeatKind = "net" | "quad" | "hl" | "big";
export type Tone = "up" | "down";

/** values：net 为 [净量]；quad / hl 为 [多头增, 多头减, 空头增, 空头减]；big 为 [买, 卖, 最高档位]。 */
export interface HeatCell {
  readonly col: number;
  readonly px: number;
  readonly values: readonly number[];
}

/** 合并后的一格覆盖几列、几个价格桶。 */
export interface CellStep {
  readonly cols: number;
  readonly bins: number;
}

export interface HeatRect extends Rect {
  readonly tone: Tone;
  /** 色阶级别，1 起；0 级不画。 */
  readonly level: number;
  /** 空心：平仓 / 减仓。 */
  readonly hollow: boolean;
  /** 方向边线画在哪一侧；单元太小时为 null。 */
  readonly edge: "top" | "bottom" | null;
}

/** 大额成交的 [col, px, tier, buy, sell] 按 (col, px) 并成一格，保留最高档位。 */
function mergeTiers(cells: NonNullable<PanoramaView["big"]>["cells"]): readonly HeatCell[] {
  const merged = new Map<string, HeatCell>();
  for (const [col, px, tier, buy, sell] of cells) {
    const key = `${col}:${px}`;
    const [oldBuy = 0, oldSell = 0, oldTier = 0] = merged.get(key)?.values ?? [];
    merged.set(key, { col, px, values: [oldBuy + buy, oldSell + sell, Math.max(oldTier, tier)] });
  }
  return [...merged.values()];
}

/** 取某一层的单元；这一层在该视图没有数据时为 null。 */
export function heatCells(view: PanoramaView, kind: HeatKind): readonly HeatCell[] | null {
  if (kind === "net") return view.net?.cells.map(([col, px, net]) => ({ col, px, values: [net] })) ?? null;
  if (kind === "big") return view.big === null ? null : mergeTiers(view.big.cells);
  const layer = view[kind];
  return layer?.cells.map(([col, px, ...values]) => ({ col, px, values })) ?? null;
}

/** 单元在屏幕上过小时，相邻多少个合并成一格（1 / 2 / 5 / 10 …）。 */
export function mergeCount(cellPx: number, minPx: number): number {
  if (cellPx >= minPx || cellPx <= 0) return 1;
  const need = minPx / cellPx;
  const power = 10 ** Math.floor(Math.log10(need));
  const unit = [1, 2, 5, 10].find((candidate) => candidate * power >= need) ?? 10;
  return unit * power;
}

export function cellStep(window: Span, domain: Span, rect: Rect, binUsd: number): CellStep {
  const { minCellPx } = PANORAMA_CONFIG.heat;
  return {
    cols: mergeCount(rect.width / (window.hi - window.lo), minCellPx),
    bins: mergeCount((rect.height * binUsd) / (domain.hi - domain.lo), minCellPx),
  };
}

/** 按步长合并相邻单元；big 的第三个值是档位，取最大而不是相加。 */
export function mergeCells(cells: readonly HeatCell[], step: CellStep, binUsd: number, kind: HeatKind): readonly HeatCell[] {
  if (step.cols === 1 && step.bins === 1) return cells;
  const size = binUsd * step.bins;
  const merged = new Map<string, HeatCell>();
  for (const cell of cells) {
    const col = Math.floor(cell.col / step.cols) * step.cols;
    const px = Math.floor(cell.px / size) * size;
    const key = `${col}:${px}`;
    const old = merged.get(key)?.values;
    const values = cell.values.map((value, index) => {
      const before = old?.[index] ?? 0;
      return kind === "big" && index === 2 ? Math.max(before, value) : before + value;
    });
    merged.set(key, { col, px, values });
  }
  return [...merged.values()];
}

/** 一格里用来定深浅的量：净量看绝对值；分多空两半的取较大的一半；大额成交取买卖中较大的。 */
function peak(cell: HeatCell, kind: HeatKind): number {
  const [a = 0, b = 0, c = 0, d = 0] = cell.values;
  if (kind === "net") return Math.abs(a);
  if (kind === "big") return Math.max(a, b);
  return Math.max(a + b, c + d);
}

/** 满色对应的量：非零单元的高分位。没有任何量时为 null。 */
export function heatRef(cells: readonly HeatCell[], kind: HeatKind): number | null {
  const { heat, bubble } = PANORAMA_CONFIG;
  const peaks = cells.map((cell) => peak(cell, kind)).filter((value) => value > 0);
  return quantile(peaks, kind === "big" ? bubble.refQuantile : heat.refQuantile);
}

/** 选中的热图层：单元（没有数据为 null）与满色对应的量。 */
export interface HeatModel {
  readonly kind: HeatKind | null;
  readonly cells: readonly HeatCell[] | null;
  readonly ref: number | null;
}

/** 实际画出来的热图：过密时相邻单元已合并，满色基准按合并后的单元算。 */
export interface DrawnHeat extends HeatModel {
  readonly step: CellStep;
}

export const UNMERGED: CellStep = { cols: 1, bins: 1 };

/** 合并单元并重算满色基准：沿用合并前的基准会让画面整体偏满。 */
export function drawnHeat(heat: HeatModel, step: CellStep, binUsd: number): DrawnHeat {
  const { kind, cells } = heat;
  if (kind === null || cells === null || (step.cols === 1 && step.bins === 1)) return { ...heat, step };
  const merged = mergeCells(cells, step, binUsd, kind);
  return { kind, cells: merged, ref: heatRef(merged, kind), step };
}

/** 量 → 色阶级别：开方后等分，小量也看得见；有量至少 1 级，满色封顶。 */
export function heatLevel(value: number, ref: number | null, levels: number): number {
  const abs = Math.abs(value);
  if (abs === 0 || ref === null || ref <= 0) return 0;
  return Math.min(levels, Math.max(1, Math.ceil(Math.sqrt(abs / ref) * levels - 1e-9)));
}

/** 色阶每一级的下界（图例用）：级别 i 覆盖 ((i−1)/n)² × ref 以上。 */
export function levelFloors(ref: number, levels: number): readonly number[] {
  return Array.from({ length: levels }, (_, index) => ref * (index / levels) ** 2);
}

export interface HeatGeometry {
  readonly window: Span;
  readonly domain: Span;
  readonly rect: Rect;
  readonly binUsd: number;
  readonly step: CellStep;
}

/** 一格的像素矩形（取整避免相邻单元之间出现半透明缝）；完全在视野外为 null。 */
export function cellBox(cell: Pick<HeatCell, "col" | "px">, geo: HeatGeometry): Rect | null {
  const { window, domain, rect, step, binUsd } = geo;
  if (cell.col + step.cols <= window.lo || cell.col >= window.hi) return null;
  if (cell.px + binUsd * step.bins <= domain.lo || cell.px >= domain.hi) return null;
  const x0 = Math.round(colToX(cell.col, window, rect));
  const x1 = Math.round(colToX(cell.col + step.cols, window, rect));
  const y0 = Math.round(priceToY(cell.px + binUsd * step.bins, domain, rect));
  const y1 = Math.round(priceToY(cell.px, domain, rect));
  const gap = (size: number): number => (size >= PANORAMA_CONFIG.heat.detailMinPx ? 1 : 0);
  return { x: x0, y: y0, width: Math.max(1, x1 - x0 - gap(x1 - x0)), height: Math.max(1, y1 - y0 - gap(y1 - y0)) };
}

const LEVELS = PANORAMA_CONFIG.heat.alphas.length - 1;

function netRect(cell: HeatCell, box: Rect, ref: number | null): readonly HeatRect[] {
  const net = cell.values[0] ?? 0;
  const level = heatLevel(net, ref, LEVELS);
  if (level === 0) return [];
  const buy = net > 0;
  const detailed = box.height >= PANORAMA_CONFIG.heat.detailMinPx;
  return [{ ...box, tone: buy ? "up" : "down", level, hollow: false, edge: detailed ? (buy ? "top" : "bottom") : null }];
}

/** 半格：增在下、减在上，按量分高度；同一半用同一级深浅。 */
function halfRects(box: Rect, add: number, sub: number, tone: Tone, ref: number | null): readonly HeatRect[] {
  const total = add + sub;
  const level = heatLevel(total, ref, LEVELS);
  if (level === 0) return [];
  const subH = add === 0 ? box.height : Math.round((box.height * sub) / total);
  const part = (y: number, height: number, hollow: boolean): HeatRect => ({
    x: box.x,
    y,
    width: box.width,
    height,
    tone,
    level,
    hollow,
    edge: null,
  });
  return [part(box.y, subH, true), part(box.y + subH, box.height - subH, false)].filter((rect) => rect.height > 0);
}

/** 左半多头、右半空头；窄到分不开时只画量大的一侧。 */
function flowRects(cell: HeatCell, box: Rect, ref: number | null): readonly HeatRect[] {
  const [longAdd = 0, longSub = 0, shortAdd = 0, shortSub = 0] = cell.values;
  if (box.width < 4) {
    return longAdd + longSub >= shortAdd + shortSub
      ? halfRects(box, longAdd, longSub, "up", ref)
      : halfRects(box, shortAdd, shortSub, "down", ref);
  }
  const half = Math.floor(box.width / 2);
  return [
    ...halfRects({ ...box, width: half }, longAdd, longSub, "up", ref),
    ...halfRects({ ...box, x: box.x + half, width: box.width - half }, shortAdd, shortSub, "down", ref),
  ];
}

/** 净量 / 四象限 / HL 大户三种热图要画的矩形；视野外的单元不产生矩形。 */
export function heatRects(
  cells: readonly HeatCell[],
  kind: Exclude<HeatKind, "big">,
  ref: number | null,
  geo: HeatGeometry,
): readonly HeatRect[] {
  return cells.flatMap((cell) => {
    const box = cellBox(cell, geo);
    if (box === null) return [];
    return kind === "net" ? netRect(cell, box, ref) : flowRects(cell, box, ref);
  });
}

/** 大额主动成交：上半圆为买、下半圆为卖，面积与量成正比。 */
export interface Bubble {
  readonly x: number;
  readonly y: number;
  readonly buyR: number;
  readonly sellR: number;
  /** 这一格里出现过的最高档位 1–3。 */
  readonly tier: number;
}

export function bubbles(cells: readonly HeatCell[], ref: number | null, geo: HeatGeometry): readonly Bubble[] {
  if (ref === null) return [];
  const { minR, maxR } = PANORAMA_CONFIG.bubble;
  const radius = (value: number): number =>
    value <= 0 ? 0 : Math.max(minR, Math.min(1, Math.sqrt(value / ref)) * maxR);
  return cells.flatMap((cell) => {
    const box = cellBox(cell, geo);
    const [buy = 0, sell = 0, tier = 1] = cell.values;
    if (box === null || buy + sell <= 0) return [];
    return [{ x: box.x + box.width / 2, y: box.y + box.height / 2, buyR: radius(buy), sellR: radius(sell), tier }];
  });
}

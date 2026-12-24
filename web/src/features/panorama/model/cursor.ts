import type { PanoramaView } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { priceRectOf, regionAt } from "../geometry/layout.ts";
import type { RegionId, StageLayout } from "../geometry/layout.ts";
import { clamp, priceToY, xToCol, yToPrice } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";
import { axisCols } from "../geometry/viewport.ts";
import type { PlacedLine, PlacedMarker } from "./structures.ts";

/** 十字光标：落在哪一列、哪个价位。用数据坐标而不是像素，缩放平移后仍指着同一处。 */
export interface Cursor {
  readonly region: RegionId;
  /** 列下标；剖面泳道上没有时间含义，为 null。 */
  readonly col: number | null;
  /** 价格；时间泳道上没有价格含义，为 null。 */
  readonly price: number | null;
  /** 键盘移动的光标要给读屏播报，鼠标的不播。 */
  readonly source: "pointer" | "keyboard";
}

export interface CursorGeometry {
  readonly layout: StageLayout;
  readonly window: Span;
  readonly domain: Span;
}

type Grid = Pick<PanoramaView, "cols" | "live_candle" | "bin_usd">;

const TIME_REGIONS: readonly RegionId[] = ["main", "cvd", "oi", "flow"];

/** 指针位置 → 光标；落在空白处为 null。 */
export function cursorAt(x: number, y: number, geo: CursorGeometry, grid: Grid): Cursor | null {
  const region = regionAt(geo.layout, x, y);
  if (region === null) return null;
  const rect = priceRectOf(geo.layout, region);
  const col = TIME_REGIONS.includes(region)
    ? clamp(Math.floor(xToCol(x, geo.window, geo.layout.main)), 0, axisCols(grid) - 1)
    : null;
  return { region, col, price: rect === null ? null : yToPrice(y, geo.domain, rect), source: "pointer" };
}

type TimeGrid = Pick<PanoramaView, "id" | "cols" | "live_candle" | "col_ms" | "start_ms">;

/**
 * 换了一份网格后光标落在哪：换了视图就收起；同一视图右移时跟着原来的时刻走，移出左边界也收起。
 * 列号是相对网格起点的，原样留着就会指到另一个时刻、甚至视图之外。只有价格的光标不受影响。
 */
export function rebaseCursor(cursor: Cursor | null, from: TimeGrid, to: TimeGrid): Cursor | null {
  if (cursor === null || cursor.col === null) return cursor;
  if (from.id !== to.id || from.cols !== to.cols || from.col_ms !== to.col_ms) return null;
  const shift = Math.round((to.start_ms - from.start_ms) / to.col_ms);
  const col = cursor.col - shift;
  if (col < 0 || col >= axisCols(to)) return null;
  return shift === 0 ? cursor : { ...cursor, col };
}

export type CursorMove = "left" | "right" | "up" | "down";

/**
 * 键盘移动光标：左右一列、上下一个价格桶（停在桶的中点）。
 * 第一次按键时出现在最新一列、价格范围中间。
 */
export function moveCursor(cursor: Cursor | null, move: CursorMove, geo: CursorGeometry, grid: Grid): Cursor {
  const lastCol = clamp(Math.ceil(geo.window.hi) - 1, 0, axisCols(grid) - 1);
  const mid = (geo.domain.lo + geo.domain.hi) / 2;
  if (cursor === null) return { region: "main", col: lastCol, price: binCenter(mid, grid.bin_usd), source: "keyboard" };
  const col = cursor.col ?? lastCol;
  const price = cursor.price ?? mid;
  const dCol = move === "left" ? -1 : move === "right" ? 1 : 0;
  const dBin = move === "down" ? -1 : move === "up" ? 1 : 0;
  const bin = Math.floor(price / grid.bin_usd) + dBin;
  const lowest = Math.floor(geo.domain.lo / grid.bin_usd);
  const highest = Math.max(lowest, Math.ceil(geo.domain.hi / grid.bin_usd) - 1);
  return {
    region: "main",
    col: clamp(col + dCol, 0, axisCols(grid) - 1),
    price: (clamp(bin, lowest, highest) + 0.5) * grid.bin_usd,
    source: "keyboard",
  };
}

function binCenter(price: number, binUsd: number): number {
  return (Math.floor(price / binUsd) + 0.5) * binUsd;
}

export interface MarkHits {
  readonly line: PlacedLine | null;
  readonly marker: PlacedMarker | null;
}

function nearest<T extends { readonly y: number }>(items: readonly T[], y: number, reach: number): T | null {
  return items.reduce<T | null>((best, item) => {
    const distance = Math.abs(item.y - y);
    return distance <= reach && (best === null || distance < Math.abs(best.y - y)) ? item : best;
  }, null);
}

export interface HitInput {
  readonly cursor: Cursor;
  readonly domain: Span;
  readonly main: Rect;
  readonly binUsd: number;
  readonly lines: readonly PlacedLine[];
  readonly markers: readonly PlacedMarker[];
}

/**
 * 光标碰到的结构线与已发生标记（各取最近的一个）。标记按「同一列、价位相近」判断；
 * 键盘光标一次跳一个价格桶，容差放宽到半个桶高，免得有的标记永远选不中。
 */
export function hitMarks({ cursor, domain, main, binUsd, lines, markers }: HitInput): MarkHits {
  if (cursor.region !== "main" || cursor.col === null || cursor.price === null) return { line: null, marker: null };
  const y = priceToY(cursor.price, domain, main);
  const halfBin = (binUsd / 2 / (domain.hi - domain.lo)) * main.height;
  const { hitPx } = PANORAMA_CONFIG.marks;
  const reach = cursor.source === "keyboard" ? Math.max(hitPx, halfBin) : hitPx;
  return {
    line: nearest(lines, y, reach),
    marker: nearest(markers.filter((marker) => marker.col === cursor.col), y, reach),
  };
}

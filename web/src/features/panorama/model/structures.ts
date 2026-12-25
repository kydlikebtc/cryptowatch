import type { LadderBlock, LadderItem, LadderSide } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { colToX, priceToY } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";
import { msToCol } from "../geometry/viewport.ts";

/**
 * 结构线（梯度图「参考价位」条目）与已发生标记（「已发生」条目）。纯函数。
 * 输入是到手的梯度块（行情侧、链上侧，缺哪个就少哪个），这里只做拼接与换算，不改条目内容。
 */

export interface StructureCategory {
  readonly id: string;
  readonly name: string;
  readonly side: LadderSide;
  /** 在自己那一侧里的序号，决定色标。 */
  readonly index: number;
  /** 模型 / 公开聚合推算的类别：虚线或空心，名称后带「估算」。 */
  readonly estimate: boolean;
  readonly count: number;
}

export interface StructureItem {
  readonly key: string;
  readonly item: LadderItem;
  readonly category: StructureCategory;
}

export interface StructureSet {
  readonly categories: readonly StructureCategory[];
  readonly upcoming: readonly StructureItem[];
  readonly past: readonly StructureItem[];
}

function isEstimate(id: string): boolean {
  return (PANORAMA_CONFIG.estimateCategories as readonly string[]).includes(id);
}

function categoriesOf(blocks: readonly LadderBlock[]): readonly StructureCategory[] {
  const seen = new Map<string, LadderBlock["categories"][number]>();
  for (const category of blocks.flatMap((block) => block.categories)) {
    if (!seen.has(category.id)) seen.set(category.id, category);
  }
  const items = blocks.flatMap((block) => [...block.upcoming, ...block.past]);
  const all = [...seen.values()];
  return all.map((category) => ({
    ...category,
    index: all.filter((other) => other.side === category.side).indexOf(category),
    estimate: isEstimate(category.id),
    count: items.filter((item) => item.cat === category.id).length,
  }));
}

/** 把若干个梯度块拼成一份结构清单；类别未登记的条目丢弃（契约不允许出现，防御一下）。 */
export function collectStructures(blocks: readonly LadderBlock[]): StructureSet {
  const categories = categoriesOf(blocks);
  const byId = new Map(categories.map((category) => [category.id, category]));
  const wrap = (side: LadderSide): readonly StructureItem[] =>
    blocks.flatMap((block, blockIndex) =>
      block[side].flatMap((item, index) => {
        const category = byId.get(item.cat);
        return category === undefined ? [] : [{ key: `${side}:${blockIndex}:${index}`, item, category }];
      }),
    );
  return { categories, upcoming: wrap("upcoming"), past: wrap("past") };
}

export interface PlacedLine extends StructureItem {
  readonly y: number;
  /** 太挤时只留优先级高的标签，线照画。 */
  readonly labelled: boolean;
}

export interface LineInput {
  readonly items: readonly StructureItem[];
  /** 关掉的类别。 */
  readonly off: ReadonlySet<string>;
  readonly domain: Span;
  readonly rect: Rect;
}

export interface PlacedLines {
  readonly lines: readonly PlacedLine[];
  /** 类别开着、但价位在视野之外的条数。 */
  readonly outside: number;
}

/** 视野内的结构线。按优先级取前若干条；标签按优先级占位，间距不够的不标。 */
export function placeLines({ items, off, domain, rect }: LineInput): PlacedLines {
  const { labelGapPx, maxLines } = PANORAMA_CONFIG.marks;
  const enabled = items.filter((entry) => !off.has(entry.category.id));
  const inside = enabled.filter(({ item }) => item.price > domain.lo && item.price < domain.hi);
  const ranked = [...inside].sort((a, b) => b.item.priority - a.item.priority).slice(0, maxLines);
  const taken: number[] = [];
  const lines = ranked.map((entry): PlacedLine => {
    const y = priceToY(entry.item.price, domain, rect);
    const fits = y - rect.y >= labelGapPx && taken.every((other) => Math.abs(other - y) >= labelGapPx);
    if (fits) taken.push(y);
    return { ...entry, y, labelled: fits };
  });
  return { lines, outside: enabled.length - inside.length };
}

export interface PlacedMarker extends StructureItem {
  /** 所在的列下标。 */
  readonly col: number;
  readonly x: number;
  readonly y: number;
  readonly dir: 1 | 0 | -1;
}

export interface MarkerInput extends LineInput {
  readonly window: Span;
  readonly view: { readonly start_ms: number; readonly col_ms: number };
}

/** 视野内的已发生标记；没有时刻的条目（老版本数据）没法定位，不画。 */
export function placeMarkers({ items, off, domain, rect, window, view }: MarkerInput): readonly PlacedMarker[] {
  return items.flatMap((entry): PlacedMarker[] => {
    const { price, time_ms: timeMs, dir } = entry.item;
    if (timeMs === null || off.has(entry.category.id)) return [];
    const col = msToCol(timeMs, view);
    if (col < window.lo || col > window.hi || price <= domain.lo || price >= domain.hi) return [];
    return [{ ...entry, col: Math.floor(col), x: colToX(col, window, rect), y: priceToY(price, domain, rect), dir: dir ?? 0 }];
  });
}

/** 标记的形状：▲ 偏多、▼ 偏空、◆ 无方向（与梯度图的记号一致）。 */
export function markerPath(dir: 1 | 0 | -1, r: number): string {
  if (dir === 1) return `M0,${-r} L${r},${r * 0.8} L${-r},${r * 0.8} Z`;
  if (dir === -1) return `M0,${r} L${r},${-r * 0.8} L${-r},${-r * 0.8} Z`;
  return `M0,${-r} L${r},0 L0,${r} L${-r},0 Z`;
}

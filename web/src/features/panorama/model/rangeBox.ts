import type { PanoramaView, RangeBlock, RangeInfo } from "../../../contract/index.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { clamp, colToX, priceToY } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";
import { msToCol } from "../geometry/viewport.ts";

/** 1H / 4H 动态箱体框的取数与摆放（纯函数）。 */

export const RANGE_BOX_MODES = ["1h", "4h", "both", "off"] as const;
export type RangeBoxMode = (typeof RANGE_BOX_MODES)[number];
export type RangeFrame = "1h" | "4h";

export interface RangeBox {
  readonly frame: RangeFrame;
  /** 已经破位结束的上一个箱体：画虚线。 */
  readonly broken: boolean;
  readonly startMs: number;
  /** 当前箱体还没结束，为 null：一直画到时间轴右端。 */
  readonly endMs: number | null;
  readonly high: number;
  readonly low: number;
}

const FRAME_NAME: Readonly<Record<RangeFrame, string>> = { "1h": "1H", "4h": "4H" };

function framesOf(mode: RangeBoxMode): readonly RangeFrame[] {
  if (mode === "off") return [];
  return mode === "both" ? ["4h", "1h"] : [mode];
}

function infoOf(block: RangeBlock, frame: RangeFrame): RangeInfo {
  return frame === "4h" ? block.range_4h : block.range_1h;
}

function currentBox(info: RangeInfo, frame: RangeFrame): readonly RangeBox[] {
  const { in_range: inRange, start_ms: startMs, high, low } = info;
  if (!inRange || startMs === null || high === null || low === null) return [];
  return [{ frame, broken: false, startMs, endMs: null, high, low }];
}

function brokenBox({ prev_range: prev }: RangeInfo, frame: RangeFrame): readonly RangeBox[] {
  if (prev === null) return [];
  return [{ frame, broken: true, startMs: prev.start_ms, endMs: prev.end_ms, high: prev.high, low: prev.low }];
}

/** 要画的箱体：每个周期至多两个（上一个、当前）。 */
export function rangeBoxes(block: RangeBlock | null, mode: RangeBoxMode): readonly RangeBox[] {
  if (block === null) return [];
  return framesOf(mode).flatMap((frame) => {
    const info = infoOf(block, frame);
    return [...brokenBox(info, frame), ...currentBox(info, frame)];
  });
}

export interface PlacedBox extends Rect {
  readonly key: string;
  readonly box: RangeBox;
  /** 边线（x1, y1, x2, y2）：被视野裁掉的那一边不画，免得把视野边缘当成箱体边界。 */
  readonly edges: readonly (readonly [number, number, number, number])[];
  /** 太窄放不下时为 null。 */
  readonly label: { readonly x: number; readonly y: number; readonly text: string } | null;
}

export interface BoxInput {
  readonly boxes: readonly RangeBox[];
  readonly domain: Span;
  readonly window: Span;
  readonly rect: Rect;
  readonly view: Pick<PanoramaView, "start_ms" | "col_ms">;
}

/** 标签至少要这么宽才放得下；4H 贴上沿、1H 贴下沿，两个周期重叠时不叠字。 */
const LABEL_MIN_W = 150;
const LABEL_MIN_H = 18;
const LABEL_INSET = 5;
const LABEL_TOP = 13;

function labelOf(box: RangeBox, area: Rect): PlacedBox["label"] {
  if (area.width < LABEL_MIN_W || area.height < LABEL_MIN_H) return null;
  const name = `${box.broken ? "上一个 " : ""}${FRAME_NAME[box.frame]} 箱体`;
  return {
    x: area.x + LABEL_INSET,
    y: box.frame === "4h" ? area.y + LABEL_TOP : area.y + area.height - LABEL_INSET,
    text: `${name} ${fmtLevel(box.low)} – ${fmtLevel(box.high)}`,
  };
}

/** 把箱体裁到主画布里；完全在视野外的不画。 */
export function placeBoxes({ boxes, domain, window, rect, view }: BoxInput): readonly PlacedBox[] {
  return boxes.flatMap((box): PlacedBox[] => {
    const from = msToCol(box.startMs, view);
    const to = box.endMs === null ? window.hi : msToCol(box.endMs, view);
    if (from >= window.hi || to <= window.lo || box.low >= domain.hi || box.high <= domain.lo) return [];
    const x1 = colToX(clamp(from, window.lo, window.hi), window, rect);
    const x2 = colToX(clamp(to, window.lo, window.hi), window, rect);
    const y1 = priceToY(clamp(box.high, domain.lo, domain.hi), domain, rect);
    const y2 = priceToY(clamp(box.low, domain.lo, domain.hi), domain, rect);
    const area = { x: x1, y: y1, width: x2 - x1, height: y2 - y1 };
    const edges = [
      ...(box.high < domain.hi ? [[x1, y1, x2, y1] as const] : []),
      ...(box.low > domain.lo ? [[x1, y2, x2, y2] as const] : []),
      ...(from > window.lo ? [[x1, y1, x1, y2] as const] : []),
      ...(box.endMs !== null && to < window.hi ? [[x2, y1, x2, y2] as const] : []),
    ];
    return [{ ...area, key: `${box.frame}:${box.broken ? "prev" : "now"}`, box, edges, label: labelOf(box, area) }];
  });
}

/** 图例里的说明：选中的周期现在没有箱体时写明，免得以为没加载出来。 */
export function rangeBoxText(block: RangeBlock | null, mode: RangeBoxMode): string {
  const legend = "实线 = 当前箱体，虚线 = 上一个（已破位）";
  if (block === null) return legend;
  const missing = framesOf(mode).filter((frame) => currentBox(infoOf(block, frame), frame).length === 0);
  if (missing.length === 0) return legend;
  return `${legend}；${missing.map((frame) => FRAME_NAME[frame]).join("、")} 现在没有成立的箱体`;
}

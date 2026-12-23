import type { Cursor } from "../model/cursor.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import type { StageLayout } from "./layout.ts";
import { clamp, colToX, priceToY } from "./scale.ts";
import type { Span } from "./scale.ts";

/** 十字光标与明细框的摆放（纯函数）。 */

export interface PriceGuide {
  readonly y: number;
  readonly x1: number;
  readonly x2: number;
  /** 价格标签所在轴的左缘。 */
  readonly axisX: number;
}

export interface Crosshair {
  /** 竖线：穿过主画布与全部时间泳道。 */
  readonly time: {
    readonly x: number;
    readonly y1: number;
    readonly y2: number;
    readonly labelX: number;
    /** 时间标签底框宽度的一半。 */
    readonly labelHalf: number;
  } | null;
  /** 横线：宽屏一条贯穿剖面泳道；窄屏主画布与堆叠的剖面各一条。 */
  readonly prices: readonly PriceGuide[];
}

/** 时间标签半宽相对价格轴宽的比例：轴宽已随字号档缩放，标签跟着它走就不会裁字。 */
const TIME_LABEL_SHARE = 0.65;

export function crosshairOf(cursor: Cursor, layout: StageLayout, window: Span, domain: Span): Crosshair {
  const { main, axis, time, profileAxis } = layout;
  const { col, price } = cursor;
  const x = col === null ? null : colToX(col + 0.5, window, main);
  const visible = x !== null && x >= main.x && x <= main.x + main.width;
  const inDomain = price !== null && price >= domain.lo && price <= domain.hi;
  const labelHalf = axis.width * TIME_LABEL_SHARE;
  const prices: PriceGuide[] = [];
  if (inDomain) {
    const right = layout.narrow ? main.width : layout.width;
    prices.push({ y: priceToY(price, domain, main), x1: main.x, x2: right, axisX: axis.x });
    if (profileAxis !== null) {
      prices.push({ y: priceToY(price, domain, profileAxis), x1: 0, x2: profileAxis.x, axisX: profileAxis.x });
    }
  }
  return {
    time: visible
      ? {
          x,
          y1: main.y,
          y2: time.y,
          labelX: clamp(x, main.x + labelHalf, main.x + main.width - labelHalf),
          labelHalf,
        }
      : null,
    prices,
  };
}

export interface TipBox {
  readonly x: number;
  readonly y: number;
  readonly width: number;
}

/** 明细框贴在光标的对侧，不挡住正在看的地方；看堆叠的剖面时放到剖面区里。 */
export function tipBox(cursor: Cursor, layout: StageLayout, window: Span): TipBox {
  const { width: wide, narrowWidth, inset } = PANORAMA_CONFIG.tip;
  const { main } = layout;
  const width = Math.min(layout.narrow ? narrowWidth : wide, main.width - inset * 2);
  const profile = cursor.region === "liq" || cursor.region === "pos";
  const area = profile && layout.narrow ? (layout.liq ?? layout.pos ?? main) : main;
  const x = cursor.col === null ? main.x + main.width : colToX(cursor.col + 0.5, window, main);
  const onRight = x < main.x + main.width / 2 || (profile && (!layout.narrow || cursor.region === "liq"));
  return { x: onRight ? main.x + main.width - width - inset : main.x + inset, y: area.y + inset, width };
}

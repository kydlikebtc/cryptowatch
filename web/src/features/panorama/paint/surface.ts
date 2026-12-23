import { createLogger } from "../../../lib/logger.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import type { Rect } from "../geometry/scale.ts";

const log = createLogger("panorama.paint");

export type Ctx = CanvasRenderingContext2D;

/** 浏览器不支持二维画布（或测试环境没有）时为 null：图形不画，文字替代照常可用。 */
export function contextOf(canvas: HTMLCanvasElement | null): Ctx | null {
  if (canvas === null || typeof CanvasRenderingContext2D === "undefined") return null;
  return canvas.getContext("2d");
}

export interface LayerPaint {
  readonly id: string;
  /** 这一层占的区域：只清空、只重画这一块，同一张画布上的其他图层不受影响。 */
  readonly region: Rect;
  readonly draw: (ctx: Ctx) => void;
}

/** 四周多清一像素，避免抗锯齿在边缘留下残影。 */
const BLEED = 1;

/** 重绘一层，坐标单位是 CSS 像素，位图按 dpr 放大。返回耗时（毫秒）；没有画布时为 null。 */
export function paintLayer(canvas: HTMLCanvasElement | null, dpr: number, layer: LayerPaint): number | null {
  const ctx = contextOf(canvas);
  if (ctx === null) return null;
  const started = performance.now();
  const { x, y, width, height } = layer.region;
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(x - BLEED, y - BLEED, width + BLEED * 2, height + BLEED * 2);
  ctx.save();
  ctx.beginPath();
  ctx.rect(x, y, width, height);
  ctx.clip();
  layer.draw(ctx);
  ctx.restore();
  const ms = performance.now() - started;
  if (ms > PANORAMA_CONFIG.slowPaintMs) log.warn("layer.slow", { layer: layer.id, ms, dpr, region: layer.region });
  return ms;
}

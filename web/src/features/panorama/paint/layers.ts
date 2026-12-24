import { PANORAMA_CONFIG } from "../config.ts";
import type { Rect } from "../geometry/scale.ts";
import type { CandleMark } from "../model/candles.ts";
import type { Bubble, HeatRect } from "../model/heat.ts";
import type { LaneChart } from "../model/lanes.ts";
import type { BatchZone, ProfileBar } from "../model/profile.ts";
import type { Palette } from "./palette.ts";
import type { Ctx } from "./surface.ts";

/** 各图层的绘制：输入是已经算好的屏幕几何，这里只管落笔，不做任何换算。 */

const HOLLOW_FILL = 0.3;
const EDGE_PX = 2;

function heatAlpha(level: number): number {
  return PANORAMA_CONFIG.heat.alphas[level] ?? 0;
}

function hollowRect(ctx: Ctx, rect: HeatRect, alpha: number): void {
  ctx.globalAlpha = alpha * HOLLOW_FILL;
  ctx.fillRect(rect.x, rect.y, rect.width, rect.height);
  if (rect.width < 4 || rect.height < 4) return;
  ctx.globalAlpha = Math.min(1, alpha + 0.15);
  ctx.strokeRect(rect.x + 0.5, rect.y + 0.5, rect.width - 1, rect.height - 1);
}

/** 足迹热图：深浅 = 量，实心 / 空心 = 增 / 减，上下缘亮线 = 净买 / 净卖。 */
export function drawHeat(ctx: Ctx, rects: readonly HeatRect[], palette: Palette): void {
  ctx.lineWidth = 1;
  for (const tone of ["up", "down"] as const) {
    ctx.fillStyle = palette[tone];
    ctx.strokeStyle = palette[tone];
    for (const rect of rects) {
      if (rect.tone !== tone) continue;
      const alpha = heatAlpha(rect.level);
      if (rect.hollow) {
        hollowRect(ctx, rect, alpha);
        continue;
      }
      ctx.globalAlpha = alpha;
      ctx.fillRect(rect.x, rect.y, rect.width, rect.height);
      if (rect.edge === null) continue;
      ctx.globalAlpha = Math.min(1, alpha + 0.2);
      ctx.fillRect(rect.x, rect.edge === "top" ? rect.y : rect.y + rect.height - EDGE_PX, rect.width, EDGE_PX);
    }
  }
  ctx.globalAlpha = 1;
}

function halfDisc(ctx: Ctx, bubble: Bubble, r: number, upper: boolean, color: string): void {
  if (r <= 0) return;
  ctx.fillStyle = color;
  ctx.beginPath();
  ctx.arc(bubble.x, bubble.y, r, upper ? Math.PI : 0, upper ? Math.PI * 2 : Math.PI);
  ctx.closePath();
  ctx.fill();
}

/** 大额主动成交：上半圆买、下半圆卖；最高档位的加一圈描边。 */
export function drawBubbles(ctx: Ctx, list: readonly Bubble[], palette: Palette): void {
  for (const bubble of list) {
    ctx.globalAlpha = 0.72;
    halfDisc(ctx, bubble, bubble.buyR, true, palette.up);
    halfDisc(ctx, bubble, bubble.sellR, false, palette.down);
    if (bubble.tier < 3) continue;
    ctx.globalAlpha = 0.9;
    ctx.strokeStyle = palette.text;
    ctx.lineWidth = 1;
    ctx.beginPath();
    ctx.arc(bubble.x, bubble.y, Math.max(bubble.buyR, bubble.sellR) + 1.5, 0, Math.PI * 2);
    ctx.stroke();
  }
  ctx.globalAlpha = 1;
}

/** 一段时间没有数据的底纹（例如大额成交采集上线之前）。 */
export function drawGap(ctx: Ctx, rect: Rect, palette: Palette): void {
  if (rect.width <= 0) return;
  ctx.globalAlpha = 0.35;
  hatch(ctx, [rect], rect, palette.line, 9);
  ctx.globalAlpha = 1;
}

/**
 * K 线。阳线空心、阴线实心。
 * 热图开着时一律用文字色：热图已经占用了涨跌色，再用同色的 K 线会混在一起。
 */
export function drawCandles(ctx: Ctx, marks: readonly CandleMark[], palette: Palette, neutral: boolean): void {
  ctx.lineWidth = 1;
  for (const mark of marks) {
    const color = neutral ? palette.text : mark.up ? palette.up : palette.down;
    ctx.strokeStyle = color;
    ctx.beginPath();
    ctx.moveTo(mark.cx, mark.highY);
    ctx.lineTo(mark.cx, mark.lowY);
    ctx.stroke();
    ctx.fillStyle = mark.up ? palette.surface : color;
    ctx.fillRect(mark.x, mark.bodyY, mark.width, mark.bodyH);
    if (mark.up && mark.width >= 3) ctx.strokeRect(mark.x + 0.5, mark.bodyY, mark.width - 1, mark.bodyH);
    else if (mark.up) {
      ctx.fillStyle = color;
      ctx.fillRect(mark.x, mark.bodyY, mark.width, mark.bodyH);
    }
  }
}

/** 未收盘的实体淡到什么程度：与已收盘的实心 / 空心都不一样。 */
const LIVE_FILL = 0.3;

/** 还没收盘的那一根：虚线描边、半透明实体，颜色规则与已收盘的相同。 */
export function drawLiveCandle(ctx: Ctx, mark: CandleMark, palette: Palette, neutral: boolean): void {
  const color = neutral ? palette.text : mark.up ? palette.up : palette.down;
  ctx.lineWidth = 1;
  ctx.strokeStyle = color;
  ctx.fillStyle = color;
  ctx.setLineDash([2, 2]);
  ctx.beginPath();
  ctx.moveTo(mark.cx, mark.highY);
  ctx.lineTo(mark.cx, mark.bodyY);
  ctx.moveTo(mark.cx, mark.bodyY + mark.bodyH);
  ctx.lineTo(mark.cx, mark.lowY);
  ctx.stroke();
  ctx.globalAlpha = LIVE_FILL;
  ctx.fillRect(mark.x, mark.bodyY, mark.width, mark.bodyH);
  ctx.globalAlpha = 1;
  if (mark.width >= 3) ctx.strokeRect(mark.x + 0.5, mark.bodyY, mark.width - 1, mark.bodyH);
  ctx.setLineDash([]);
}

/** 在若干矩形的并集里画斜纹：一次裁剪、一次描边，与矩形数量无关。 */
function hatch(ctx: Ctx, rects: readonly Rect[], area: Rect, color: string, gap: number): void {
  if (rects.length === 0) return;
  ctx.save();
  ctx.beginPath();
  for (const rect of rects) ctx.rect(rect.x, rect.y, rect.width, rect.height);
  ctx.clip();
  ctx.strokeStyle = color;
  ctx.lineWidth = 1.4;
  ctx.beginPath();
  for (let x = area.x - area.height; x < area.x + area.width; x += gap) {
    ctx.moveTo(x, area.y + area.height);
    ctx.lineTo(x + area.height, area.y);
  }
  ctx.stroke();
  ctx.restore();
}

const SIDE_TONE = { long: "up", short: "down" } as const;

/** 实测剖面：实心条。 */
export function drawSolidBars(ctx: Ctx, bars: readonly ProfileBar[], palette: Palette): void {
  ctx.globalAlpha = 0.85;
  for (const side of ["long", "short"] as const) {
    ctx.fillStyle = palette[SIDE_TONE[side]];
    for (const bar of bars) {
      if (bar.side === side) ctx.fillRect(bar.x, bar.y, bar.width, bar.height);
    }
  }
  ctx.globalAlpha = 1;
}

/** 模型剖面：淡底加斜纹，和实测的实心条一眼分得开。 */
export function drawHatchedBars(ctx: Ctx, bars: readonly ProfileBar[], area: Rect, palette: Palette): void {
  for (const side of ["long", "short"] as const) {
    const own = bars.filter((bar) => bar.side === side);
    const color = palette[SIDE_TONE[side]];
    ctx.globalAlpha = 0.18;
    ctx.fillStyle = color;
    for (const bar of own) ctx.fillRect(bar.x, bar.y, bar.width, bar.height);
    ctx.globalAlpha = 0.9;
    hatch(ctx, own, area, color, PANORAMA_CONFIG.profile.hatchGapPx);
  }
  ctx.globalAlpha = 1;
}

const CONFIDENCE_ALPHA = { high: 0.42, mid: 0.28, low: 0.16 } as const;

/** CEX 批次成本区：虚线框 + 按置信度深浅的底色，中线为成本中值。 */
export function drawBatchZones(ctx: Ctx, zones: readonly BatchZone[], palette: Palette): void {
  ctx.lineWidth = 1;
  for (const zone of zones) {
    const color = zone.side === "unknown" ? palette.text3 : palette[SIDE_TONE[zone.side]];
    ctx.fillStyle = color;
    ctx.strokeStyle = color;
    ctx.globalAlpha = CONFIDENCE_ALPHA[zone.confidence];
    ctx.fillRect(zone.x, zone.y, zone.width, zone.height);
    ctx.globalAlpha = 0.9;
    ctx.setLineDash([3, 2]);
    ctx.strokeRect(zone.x + 0.5, zone.y + 0.5, Math.max(0, zone.width - 1), Math.max(0, zone.height - 1));
    ctx.setLineDash([]);
    if (zone.midY === null || zone.height < 6) continue;
    ctx.fillRect(zone.x, zone.midY - 0.5, zone.width, 1);
  }
  ctx.globalAlpha = 1;
}

/** 一条时间泳道：零线、柱、折线。 */
export function drawLane(ctx: Ctx, chart: LaneChart, rect: Rect, palette: Palette, stroke: string): void {
  for (const gap of chart.gaps) drawGap(ctx, gap, palette);
  if (chart.zeroY !== null) {
    ctx.fillStyle = palette.line;
    ctx.fillRect(rect.x, Math.round(chart.zeroY), rect.width, 1);
  }
  ctx.globalAlpha = 0.85;
  for (const bar of chart.bars) {
    ctx.fillStyle = palette[bar.tone];
    ctx.fillRect(bar.x, bar.y, bar.width, bar.height);
  }
  ctx.globalAlpha = 1;
  ctx.strokeStyle = stroke;
  ctx.fillStyle = stroke;
  ctx.lineWidth = 1.5;
  for (const segment of chart.segments) {
    const [first] = segment;
    if (first === undefined) continue;
    if (segment.length === 1) {
      ctx.fillRect(first.x - 1, first.y - 1, 2, 2);
      continue;
    }
    ctx.beginPath();
    ctx.moveTo(first.x, first.y);
    for (const point of segment.slice(1)) ctx.lineTo(point.x, point.y);
    ctx.stroke();
  }
}

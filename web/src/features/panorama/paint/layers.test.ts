import { describe, expect, it } from "vitest";

import type { HeatRect } from "../model/heat.ts";
import type { BatchZone, ProfileBar } from "../model/profile.ts";
import { fakeContext } from "../testing/fakeCanvas.ts";
import {
  drawBatchZones,
  drawBubbles,
  drawCandles,
  drawGap,
  drawHatchedBars,
  drawHeat,
  drawLane,
  drawLiveCandle,
  drawSolidBars,
} from "./layers.ts";
import type { Palette } from "./palette.ts";

const palette: Palette = {
  up: "UP", down: "DOWN", text: "TEXT", text3: "TEXT3", line: "LINE", surface: "SURFACE", info: "INFO",
};
const box = { x: 0, y: 0, width: 20, height: 10 };
const heat = (patch: Partial<HeatRect>): HeatRect => ({ ...box, tone: "up", level: 3, hollow: false, edge: null, ...patch });

describe("热图", () => {
  it("净买在上缘、净卖在下缘画亮线，不只靠颜色区分", () => {
    const { ctx, of } = fakeContext();
    drawHeat(ctx, [heat({ edge: "top" }), heat({ tone: "down", edge: "bottom" })], palette);
    const fills = of("fillRect");
    expect(fills.map((call) => [call.fill, ...call.args])).toEqual([
      ["UP", 0, 0, 20, 10],
      ["UP", 0, 0, 20, 2],
      ["DOWN", 0, 0, 20, 10],
      ["DOWN", 0, 8, 20, 2],
    ]);
    expect(fills[0]!.alpha).toBe(0.45);
    expect(fills[1]!.alpha).toBeCloseTo(0.65, 9);
    expect(ctx.globalAlpha).toBe(1);
  });

  it("平 / 减画空心：淡底加描边；太小时只留淡底", () => {
    const { ctx, of } = fakeContext();
    drawHeat(ctx, [heat({ hollow: true })], palette);
    expect(of("strokeRect")).toHaveLength(1);
    expect(of("fillRect")[0]!.alpha).toBeCloseTo(0.135, 9);
    const tiny = fakeContext();
    drawHeat(tiny.ctx, [heat({ hollow: true, width: 3 })], palette);
    expect(tiny.of("strokeRect")).toHaveLength(0);
    expect(tiny.of("fillRect")).toHaveLength(1);
  });
});

describe("大额成交", () => {
  it("上半圆买、下半圆卖；只有最高档描边；没有量的一侧不画", () => {
    const { ctx, of } = fakeContext();
    const bubble = { x: 5, y: 6, buyR: 4, sellR: 3, tier: 1 };
    drawBubbles(ctx, [bubble, { ...bubble, sellR: 0, tier: 3 }], palette);
    expect(of("fill").map((call) => call.fill)).toEqual(["UP", "DOWN", "UP"]);
    expect(of("arc").map((call) => call.args[2])).toEqual([4, 3, 4, 5.5]);
    expect(of("stroke")).toHaveLength(1);
  });

  it("采集上线之前画斜纹；没有空档就不画", () => {
    const { ctx, of } = fakeContext();
    drawGap(ctx, { ...box, width: 0 }, palette);
    expect(of("stroke")).toHaveLength(0);
    drawGap(ctx, box, palette);
    expect(of("clip")).toHaveLength(1);
    expect(of("stroke")[0]!.stroke).toBe("LINE");
  });
});

describe("K 线", () => {
  const mark = { cx: 5, x: 2, width: 6, highY: 1, lowY: 20, bodyY: 5, bodyH: 8, up: true };

  it("阳线空心、阴线实心；热图开着时用中性色", () => {
    const { ctx, of } = fakeContext();
    drawCandles(ctx, [mark, { ...mark, up: false }], palette, false);
    expect(of("stroke").map((call) => call.stroke)).toEqual(["UP", "DOWN"]);
    expect(of("fillRect").map((call) => call.fill)).toEqual(["SURFACE", "DOWN"]);
    expect(of("strokeRect")).toHaveLength(1);
    const neutral = fakeContext();
    drawCandles(neutral.ctx, [mark, { ...mark, up: false }], palette, true);
    expect(neutral.of("stroke").map((call) => call.stroke)).toEqual(["TEXT", "TEXT"]);
  });

  it("列太窄描不出空心时填实", () => {
    const { ctx, of } = fakeContext();
    drawCandles(ctx, [{ ...mark, width: 2 }], palette, false);
    expect(of("strokeRect")).toHaveLength(0);
    expect(of("fillRect").at(-1)!.fill).toBe("UP");
  });
});

describe("剖面泳道", () => {
  const bars: readonly ProfileBar[] = [
    { ...box, side: "long" },
    { ...box, side: "short" },
  ] as readonly ProfileBar[];

  it("实测画实心条，模型画淡底加斜纹", () => {
    const solid = fakeContext();
    drawSolidBars(solid.ctx, bars, palette);
    expect(solid.of("fillRect").map((call) => [call.fill, call.alpha])).toEqual([["UP", 0.85], ["DOWN", 0.85]]);
    expect(solid.of("clip")).toHaveLength(0);
    const hatched = fakeContext();
    drawHatchedBars(hatched.ctx, bars, box, palette);
    expect(hatched.of("fillRect").map((call) => [call.fill, call.alpha])).toEqual([["UP", 0.18], ["DOWN", 0.18]]);
    expect(hatched.of("clip")).toHaveLength(2);
  });

  it("批次成本区一律虚线框；方向不明用中性色；太矮不画中线", () => {
    const { ctx, of } = fakeContext();
    const zone = { ...box, side: "long", confidence: "high", midY: 4 } as BatchZone;
    drawBatchZones(ctx, [zone, { ...zone, side: "unknown", confidence: "low", height: 4 }], palette);
    expect(of("strokeRect").map((call) => call.stroke)).toEqual(["UP", "TEXT3"]);
    expect(of("setLineDash").map((call) => call.args[0])).toEqual([[3, 2], [], [3, 2], []]);
    expect(of("fillRect").map((call) => call.alpha)).toEqual([0.42, 0.9, 0.16]);
  });
});

describe("时间泳道", () => {
  it("零线、柱、折线；孤立的点画成小方块，缺口不连线", () => {
    const { ctx, of } = fakeContext();
    const chart = {
      range: { lo: -1, hi: 1 },
      zeroY: 5.4,
      bars: [{ ...box, tone: "down" as const }],
      segments: [[{ x: 1, y: 2 }, { x: 3, y: 4 }], [{ x: 9, y: 9 }], []],
      gaps: [],
    };
    drawLane(ctx, chart, box, palette, "INFO");
    expect(of("fillRect").map((call) => [call.fill, ...call.args])).toEqual([
      ["LINE", 0, 5, 20, 1],
      ["DOWN", 0, 0, 20, 10],
      ["INFO", 8, 8, 2, 2],
    ]);
    expect(of("stroke")).toHaveLength(1);
    expect(of("lineTo")).toHaveLength(1);
  });

  it("缺数据的时段铺底纹，与没有柱子的 0 分得开", () => {
    const { ctx, of } = fakeContext();
    const empty = { range: { lo: 0, hi: 1 }, zeroY: 5, bars: [], segments: [], gaps: [] };
    drawLane(ctx, empty, box, palette, "INFO");
    expect(of("clip")).toHaveLength(0);
    drawLane(ctx, { ...empty, gaps: [{ ...box, width: 8 }] }, box, palette, "INFO");
    expect(of("clip")).toHaveLength(1);
  });
});

describe("未收盘的 K 线", () => {
  const mark = { cx: 10.5, x: 8, width: 5, highY: 2, lowY: 30, bodyY: 10, bodyH: 8, up: true };

  it("虚线描边、半透明实体，与已收盘的分得开；画完恢复画笔", () => {
    const { ctx, of } = fakeContext();
    drawLiveCandle(ctx, mark, palette, false);
    expect(of("setLineDash").map((call) => call.args[0])).toEqual([[2, 2], []]);
    expect(of("fillRect")[0]).toMatchObject({ args: [8, 10, 5, 8], fill: "UP", alpha: 0.3 });
    expect(of("strokeRect")[0]!.args).toEqual([8.5, 10, 4, 8]);
    expect(ctx.globalAlpha).toBe(1);
  });

  it("颜色规则与已收盘的相同；太窄时不描实体边", () => {
    const down = fakeContext();
    drawLiveCandle(down.ctx, { ...mark, up: false, width: 2 }, palette, false);
    expect(down.of("fillRect")[0]!.fill).toBe("DOWN");
    expect(down.of("strokeRect")).toHaveLength(0);
    const neutral = fakeContext();
    drawLiveCandle(neutral.ctx, mark, palette, true);
    expect(neutral.of("fillRect")[0]!.fill).toBe("TEXT");
  });
});

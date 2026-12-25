import { describe, expect, it } from "vitest";

import type { PanoramaLanes } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { cumulative, cvdLane, flowLane, oiLane } from "./lanes.ts";

const views = blockFixture("panorama").payload.views;
const RECT = { x: 0, y: 100, width: 480, height: 60 };
const FULL = { lo: 0, hi: 48 };

function lanes(patch: Partial<PanoramaLanes>): PanoramaLanes {
  return {
    cvd_btc: [1, -2, null, 4],
    oi_btc: [100, 110, null, 90],
    liq_long_usd_m: [0, 2, null, 1],
    liq_short_usd_m: [4, 0, null, 0],
    liq_lower_bound: true,
    ...patch,
  };
}
const FOUR = { lo: 0, hi: 4 };

describe("累计净量", () => {
  it("缺列为 null，之后接着累计", () => {
    expect(cumulative([1, -2, null, 4])).toEqual([1, -1, null, 3]);
  });
});

describe("时间泳道", () => {
  it("CVD：累计折线在缺列处断开；跨过零时给零线", () => {
    const chart = cvdLane(lanes({}), FOUR, RECT);
    expect(chart.bars).toEqual([]);
    expect(chart.segments.map((segment) => segment.length)).toEqual([2, 1]);
    expect(chart.range).toEqual({ lo: -1, hi: 3 });
    expect(chart.zeroY).toBeCloseTo(103 + 54 * 0.75, 6);
    expect(cvdLane(lanes({ cvd_btc: [1, 2, 3, 4] }), FOUR, RECT).zeroY).toBeNull();
    for (const point of chart.segments.flat()) {
      expect(point.y).toBeGreaterThanOrEqual(RECT.y);
      expect(point.y).toBeLessThanOrEqual(RECT.y + RECT.height);
    }
  });

  it("OI：纵轴铺满窗口内高低点；1h 视图没有 OI，返回空图而不是 0", () => {
    const chart = oiLane(lanes({}), FOUR, RECT);
    expect(chart.range).toEqual({ lo: 90, hi: 110 });
    expect(chart.segments[0]![1]!.y).toBeLessThan(chart.segments[0]![0]!.y);
    expect(oiLane(views[0]!.lanes, { lo: 0, hi: 60 }, RECT)).toEqual({
      bars: [],
      segments: [],
      zeroY: null,
      range: null,
      gaps: [],
    });
  });

  it("全程持平的序列画在中间", () => {
    const chart = oiLane(lanes({ oi_btc: [5, 5, 5, 5] }), FOUR, RECT);
    expect(chart.segments[0]!.every((point) => point.y === 130)).toBe(true);
  });

  it("强平：空头向上、多头向下，共用比例；全为 null 时返回空图", () => {
    const chart = flowLane(lanes({}), FOUR, RECT);
    expect(chart.bars.map((bar) => bar.tone)).toEqual(["up", "down", "down"]);
    expect(chart.bars[0]!.height).toBeCloseTo(chart.bars[1]!.height * 2, 6);
    const none = lanes({ liq_long_usd_m: [null, null, null, null], liq_short_usd_m: [null, null, null, null] });
    expect(flowLane(none, FOUR, RECT).range).toBeNull();
    const zero = lanes({ liq_long_usd_m: [0, 0, 0, 0], liq_short_usd_m: [0, 0, 0, 0] });
    expect(flowLane(zero, FOUR, RECT)).toMatchObject({ bars: [], range: { lo: 0, hi: 0 } });
    expect(cvdLane(lanes({ cvd_btc: [null, null, null, null] }), FOUR, RECT).range).toBeNull();
  });

  it("强平：缺数据的时段单独标出来，不与「没有强平」混在一起", () => {
    const blank = [null, null, 0, 0, null, 3, null];
    const patch = lanes({ liq_long_usd_m: blank, liq_short_usd_m: blank });
    const chart = flowLane(patch, { lo: 0.5, hi: 7 }, { ...RECT, width: 650 });
    expect(chart.gaps).toEqual([
      { x: 0, y: 100, width: 150, height: 60 },
      { x: 350, y: 100, width: 100, height: 60 },
      { x: 550, y: 100, width: 100, height: 60 },
    ]);
    expect(flowLane(lanes({ liq_long_usd_m: [0, 0, 0, 0], liq_short_usd_m: [0, 0, 0, 0] }), FOUR, RECT).gaps).toEqual([]);
    expect(cvdLane(lanes({}), FOUR, RECT).gaps).toEqual([]);
  });

  it("强平：收得不全的列只知道一侧时，柱子照画、底纹也照画", () => {
    const partial = lanes({ liq_long_usd_m: [0, 3, 0, 0], liq_short_usd_m: [0, null, 0, 0] });
    const chart = flowLane(partial, FOUR, RECT);
    expect(chart.bars.map((bar) => bar.tone)).toEqual(["down"]);
    expect(chart.gaps).toHaveLength(1);
    const [bar, gap] = [chart.bars[0]!, chart.gaps[0]!];
    expect(bar.x >= gap.x && bar.x + bar.width <= gap.x + gap.width).toBe(true);
  });

  it("只算窗口内的列，柱子不越出泳道左右边界", () => {
    const view = views[5]!;
    const part = flowLane(view.lanes, { lo: 10.5, hi: 22.5 }, RECT);
    expect(part.bars.length).toBeLessThanOrEqual(26);
    for (const bar of part.bars) {
      expect(bar.x).toBeGreaterThanOrEqual(RECT.x);
      expect(bar.x + bar.width).toBeLessThanOrEqual(RECT.x + RECT.width + 1e-6);
    }
    expect(cvdLane(views[3]!.lanes, FULL, RECT).segments[0]).toHaveLength(48);
  });
});

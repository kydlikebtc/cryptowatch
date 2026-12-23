import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import { CHAIN_CONFIG } from "../chainConfig.ts";
import { barAt, liqMapChart, priceTicks } from "./liqMapChart.ts";

const map = blockFixture("hl_positions").payload.liq_map!;
const PRICE = 97_405;
const chart = liqMapChart(map, PRICE, CHAIN_CONFIG.liqMap)!;
const { box } = CHAIN_CONFIG.liqMap;

describe("清算地图几何", () => {
  it("价格轴向上为高：空头档都在现价线上方、多头档都在下方", () => {
    const priceY = chart.priceY!;
    for (const bar of chart.bars) {
      if (bar.side === "short") expect(bar.y + bar.height).toBeLessThanOrEqual(priceY);
      else expect(bar.y).toBeGreaterThanOrEqual(priceY);
    }
    expect(chart.bars).toHaveLength(map.bins.length);
  });

  it("最重的一档占满横轴，其余按比例；都不越出画布", () => {
    const widths = chart.bars.map((b) => b.width);
    const inner = box.width - box.left - box.right;
    expect(Math.max(...widths)).toBeCloseTo(inner, 1);
    const heaviest = chart.bars.find((b) => b.width === Math.max(...widths))!;
    expect(heaviest.bin.px).toBe(83_750);
    for (const bar of chart.bars) {
      expect(bar.y).toBeGreaterThanOrEqual(0);
      expect(bar.y + bar.height).toBeLessThanOrEqual(box.height);
      expect(bar.height).toBeGreaterThanOrEqual(CHAIN_CONFIG.liqMap.minBarHeight);
    }
  });

  it("金额标注：每侧至多几个，彼此不重叠，也不压住现价标签", () => {
    const labelled = chart.bars.filter((b) => b.labelled);
    expect(labelled.filter((b) => b.side === "long").length).toBeLessThanOrEqual(CHAIN_CONFIG.liqMap.labelsPerSide);
    const centers = [...labelled.map((b) => b.y + b.height / 2), chart.priceY!].sort((a, b) => a - b);
    for (let i = 1; i < centers.length; i += 1) {
      expect(centers[i]! - centers[i - 1]!).toBeGreaterThanOrEqual(CHAIN_CONFIG.liqMap.labelGap);
    }
  });

  it("磁力范围：以现价为中心的上下界；没有磁力就不画", () => {
    expect(chart.magnetZone!.y0).toBeLessThan(chart.priceY!);
    expect(chart.magnetZone!.y1).toBeGreaterThan(chart.priceY!);
    expect(liqMapChart({ ...map, magnet: null }, PRICE, CHAIN_CONFIG.liqMap)!.magnetZone).toBeNull();
  });

  it("没有现价：照样出图，只是没有现价线与磁力范围", () => {
    const noPrice = liqMapChart(map, null, CHAIN_CONFIG.liqMap)!;
    expect(noPrice.priceY).toBeNull();
    expect(noPrice.magnetZone).toBeNull();
    expect(noPrice.bars).toHaveLength(map.bins.length);
  });

  it("一档也没有：返回 null", () => {
    expect(liqMapChart({ ...map, bins: [] }, PRICE, CHAIN_CONFIG.liqMap)).toBeNull();
  });

  it("按画布上的 y 找最近的一档（供悬停与触摸用）", () => {
    const target = chart.bars[3]!;
    expect(barAt(chart, target.y + target.height / 2)?.bin.px).toBe(target.bin.px);
    expect(barAt(chart, -50)?.bin.px).toBe(115_500);
    expect(barAt(chart, 9_999)?.bin.px).toBe(79_250);
  });
});

describe("价格刻度", () => {
  it("取整步长，落在范围内", () => {
    expect(priceTicks(79_000, 116_000, 7)).toEqual([80_000, 85_000, 90_000, 95_000, 100_000, 105_000, 110_000, 115_000]);
    expect(priceTicks(97_100, 97_900, 4)).toEqual([97_200, 97_400, 97_600, 97_800]);
  });

  it("范围为零或个数不合理：不给刻度", () => {
    expect(priceTicks(100, 100, 5)).toEqual([]);
    expect(priceTicks(100, 200, 0)).toEqual([]);
  });
});

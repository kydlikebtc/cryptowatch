import { describe, expect, it } from "vitest";

import { gexChart, lineChart, pickTicks } from "./chart.ts";

const BOX = { width: 200, height: 100, padX: 0, padY: 10 };

describe("lineChart", () => {
  it("少于两个点画不出线", () => {
    expect(lineChart([], BOX)).toBeNull();
    expect(lineChart([1], BOX)).toBeNull();
  });

  it("横向等距，纵向按最小最大值映射到留白以内（大值在上）", () => {
    const chart = lineChart([0, 5, 10], BOX)!;
    expect(chart.path).toBe("M0,90 L100,50 L200,10");
    expect(chart.min).toBe(0);
    expect(chart.max).toBe(10);
    expect(chart.yOf(5)).toBe(50);
    expect(chart.last).toEqual({ x: 200, y: 10 });
  });

  it("所有值相同：画在正中，不除以零", () => {
    const chart = lineChart([3, 3, 3], BOX)!;
    expect(chart.path).toBe("M0,50 L100,50 L200,50");
  });

  it("参考值超出数据范围时被夹到画布边缘", () => {
    const chart = lineChart([0, 10], BOX)!;
    expect(chart.yOf(100)).toBe(10);
    expect(chart.yOf(-100)).toBe(90);
  });
});

describe("gexChart", () => {
  const profile = [
    { strike: 90_000, gex_m: -10 },
    { strike: 95_000, gex_m: -5 },
    { strike: 100_000, gex_m: 20 },
    { strike: 105_000, gex_m: 0 },
  ];
  const box = { width: 400, height: 120, padX: 0, padY: 0 };

  it("空数据返回 null", () => {
    expect(gexChart([], box)).toBeNull();
  });

  it("正值柱在零轴上方、负值在下方，高度按同一比例", () => {
    const chart = gexChart(profile, box)!;
    // 值域 [-10, 20] 映射到 120 高：每单位 4 像素，零轴在 y=80。
    expect(chart.zeroY).toBe(80);
    expect(chart.bars.map((bar) => [bar.positive, Math.round(bar.y), Math.round(bar.height)])).toEqual([
      [false, 80, 40],
      [false, 80, 20],
      [true, 0, 80],
      [true, 80, 0],
    ]);
    expect(chart.bars[0]!.x).toBeLessThan(chart.bars[1]!.x);
    expect(chart.bars[0]!.width).toBeGreaterThan(0);
    expect(chart.bars[0]!.x + chart.bars[0]!.width).toBeLessThanOrEqual(100);
  });

  it("全为正（或全为负）时零轴贴边", () => {
    expect(gexChart([{ strike: 1, gex_m: 5 }], box)!.zeroY).toBe(120);
    expect(gexChart([{ strike: 1, gex_m: -5 }], box)!.zeroY).toBe(0);
  });

  it("全为零：不除以零，柱高为 0", () => {
    const chart = gexChart([{ strike: 1, gex_m: 0 }], box)!;
    expect(chart.bars[0]!.height).toBe(0);
  });

  it("xOf：价位在相邻行权价之间按比例插值，超出范围返回 null", () => {
    const chart = gexChart(profile, box)!;
    expect(chart.xOf(90_000)).toBe(50);
    expect(chart.xOf(97_500)).toBe(200);
    expect(chart.xOf(105_000)).toBe(350);
    expect(chart.xOf(80_000)).toBeNull();
    expect(chart.xOf(110_000)).toBeNull();
    expect(chart.xOf(null)).toBeNull();
  });
});

describe("pickTicks", () => {
  it("不超过上限时全取；超过时等距抽取并保留首尾", () => {
    expect(pickTicks(3, 8)).toEqual([0, 1, 2]);
    expect(pickTicks(15, 8)).toEqual([0, 2, 4, 6, 8, 10, 12, 14]);
    expect(pickTicks(10, 4)).toEqual([0, 3, 6, 9]);
    expect(pickTicks(0, 4)).toEqual([]);
    expect(pickTicks(5, 1)).toEqual([0]);
  });
});

import { describe, expect, it } from "vitest";

import { clamp, colToX, contains, niceStep, priceTicks, priceToY, quantile, timeTicks, xToCol, yToPrice } from "./scale.ts";

const RECT = { x: 10, y: 20, width: 200, height: 100 };

describe("坐标换算", () => {
  it("价格越高越靠上，且与反函数互逆", () => {
    const domain = { lo: 90_000, hi: 100_000 };
    expect(priceToY(100_000, domain, RECT)).toBe(20);
    expect(priceToY(90_000, domain, RECT)).toBe(120);
    expect(yToPrice(priceToY(96_123, domain, RECT), domain, RECT)).toBeCloseTo(96_123, 6);
  });

  it("列下标与 x 互逆，窗口可以是小数", () => {
    const window = { lo: 3.5, hi: 13.5 };
    expect(colToX(3.5, window, RECT)).toBe(10);
    expect(colToX(13.5, window, RECT)).toBe(210);
    expect(xToCol(colToX(7.25, window, RECT), window, RECT)).toBeCloseTo(7.25, 9);
  });

  it("零宽区间与零尺寸画布不产生 NaN", () => {
    expect(priceToY(5, { lo: 5, hi: 5 }, RECT)).toBe(70);
    expect(yToPrice(50, { lo: 1, hi: 2 }, { ...RECT, height: 0 })).toBe(1);
    expect(xToCol(50, { lo: 1, hi: 2 }, { ...RECT, width: 0 })).toBe(1);
  });

  it("clamp 与 contains 的边界：左上含、右下不含", () => {
    expect([clamp(-1, 0, 3), clamp(9, 0, 3), clamp(2, 0, 3)]).toEqual([0, 3, 2]);
    expect(contains(RECT, 10, 20)).toBe(true);
    expect(contains(RECT, 210, 20)).toBe(false);
    expect(contains(RECT, 10, 120)).toBe(false);
  });
});

describe("刻度", () => {
  it.each([
    [0.7, 1],
    [1.2, 2],
    [2.2, 2.5],
    [3, 5],
    [70, 100],
    [230, 250],
    [0, 1],
    [Number.NaN, 1],
  ])("niceStep(%s) = %s", (raw, expected) => {
    expect(niceStep(raw)).toBeCloseTo(expected, 9);
  });

  it("价格刻度落在整步长上，间距不小于下限", () => {
    const ticks = priceTicks({ lo: 96_880, hi: 98_100 }, 420, 34);
    expect(ticks[0]).toBe(96_900);
    expect(ticks.at(-1)).toBe(98_100);
    expect((ticks[1]! - ticks[0]!) * (420 / 1220)).toBeGreaterThanOrEqual(33);
    expect(priceTicks({ lo: 1, hi: 1 }, 420, 34)).toEqual([]);
  });

  it("时间刻度按当地整点对齐，零点标日期", () => {
    // 2026-12-17 20:00 UTC 起的 12 小时，东八区零点是 16:00 UTC、次日 0 点是 UTC 16 点。
    const start = Date.UTC(2026, 11, 17, 10);
    const ticks = timeTicks({ lo: start, hi: start + 12 * 3_600_000 }, 800, 78, -480);
    const midnight = ticks.find((tick) => tick.day);
    expect(midnight?.ms).toBe(Date.UTC(2026, 11, 17, 16));
    expect(ticks.length).toBeLessThanOrEqual(11);
    for (const tick of ticks) expect((tick.ms / 3_600_000) % 1).toBe(0);
  });

  it("跨度很大时按整天取步长；退化输入返回空", () => {
    const start = Date.UTC(2026, 0, 1);
    const ticks = timeTicks({ lo: start, hi: start + 30 * 86_400_000 }, 300, 78, 0);
    expect(ticks.every((tick) => tick.day)).toBe(true);
    expect(ticks.length).toBeLessThanOrEqual(4);
    expect(timeTicks({ lo: 5, hi: 5 }, 300, 78, 0)).toEqual([]);
  });
});

describe("quantile", () => {
  it("线性插值；空数组为 null；不改动入参", () => {
    const values = [4, 1, 3, 2];
    expect(quantile(values, 0.5)).toBe(2.5);
    expect(quantile(values, 1)).toBe(4);
    expect(quantile([], 0.5)).toBeNull();
    expect(values).toEqual([4, 1, 3, 2]);
  });
});

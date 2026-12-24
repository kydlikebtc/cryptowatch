import { describe, expect, it } from "vitest";

import type { Candle } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { candleAt, candleMarks, latestPrice, liveMark, mergeCandles } from "./candles.ts";

const view = blockFixture("panorama").payload.views[3]!;
const RECT = { x: 0, y: 0, width: 480, height: 400 };
const DOMAIN = { lo: 96_000, hi: 99_000 };

describe("K 线几何", () => {
  it("实体夹在影线之间，涨跌看收盘", () => {
    const marks = candleMarks(view, { window: { lo: 0, hi: 48 }, domain: DOMAIN, rect: RECT });
    expect(marks).toHaveLength(48);
    marks.forEach((mark, index) => {
      const [, open, , , close] = view.candles[index]!;
      expect(mark.up).toBe(close >= open);
      expect(mark.highY).toBeLessThanOrEqual(mark.bodyY + 1e-6);
      expect(mark.lowY).toBeGreaterThanOrEqual(mark.bodyY);
      expect(mark.bodyH).toBeGreaterThanOrEqual(1);
    });
  });

  it("只画窗口碰到的列", () => {
    const marks = candleMarks(view, { window: { lo: 10.5, hi: 22.5 }, domain: DOMAIN, rect: RECT });
    expect(marks).toHaveLength(13);
  });

  it("列宽不足时合并相邻列：开收取两端、高低取极值、量相加", () => {
    const rows: Candle[] = [
      [0, 10, 12, 9, 11, 1],
      [60, 11, 15, 10, 14, 2],
      [120, 14, 14, 8, 9, 3],
    ];
    const grid = { start_ms: 0, col_ms: 60 };
    expect(mergeCandles(rows, 2, grid)).toEqual([
      [0, 10, 15, 9, 14, 3],
      [120, 14, 14, 8, 9, 3],
    ]);
    expect(mergeCandles(rows, 1, grid)).toBe(rows);
    const marks = candleMarks(view, { window: { lo: 0, hi: 48 }, domain: DOMAIN, rect: { ...RECT, width: 60 } });
    expect(marks.length).toBeLessThan(48 / 2);
  });

  it("按列取 K 线，缺列为 null", () => {
    expect(candleAt(view, 5)).toBe(view.candles[5]);
    expect(candleAt({ ...view, candles: view.candles.filter((_, index) => index !== 5) }, 5)).toBeNull();
  });
});

describe("未收盘的那一根", () => {
  const live = view.live_candle!;
  const full = { window: { lo: 0, hi: 49 }, domain: DOMAIN, rect: { ...RECT, width: 490 } };

  it("独占右边界外的一列；重绘范围比这一列各窄一像素，碰不到旁边的 K 线", () => {
    const placed = liveMark(live, view, full)!;
    expect(placed.region).toEqual({ x: 481, y: 0, width: 8, height: 400 });
    expect(placed.mark.x).toBeGreaterThanOrEqual(placed.region.x);
    expect(placed.mark.x + placed.mark.width).toBeLessThanOrEqual(489);
    const last = candleMarks(view, full).at(-1)!;
    expect(last.x + last.width).toBeLessThanOrEqual(480);
  });

  it("窗口只看历史时不画；列很窄时整列都用上", () => {
    expect(liveMark(live, view, { ...full, window: { lo: 0, hi: 48 } })).toBeNull();
    const narrow = liveMark(live, view, { ...full, rect: { ...RECT, width: 98 } })!;
    expect(narrow.region).toMatchObject({ x: 96, width: 2 });
  });

  it("最近的价格先取它，没有就取最后一根的收盘价", () => {
    expect(latestPrice(view)).toBe(live[4]);
    expect(latestPrice({ ...view, live_candle: null })).toBe(view.candles.at(-1)![4]);
    expect(latestPrice({ candles: [], live_candle: null })).toBeNull();
  });
});

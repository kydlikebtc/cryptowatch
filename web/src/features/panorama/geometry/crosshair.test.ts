import { describe, expect, it } from "vitest";

import type { Cursor } from "../model/cursor.ts";
import { crosshairOf, tipBox } from "./crosshair.ts";
import { computeLayout } from "./layout.ts";

const show = { liq: true, pos: true, lanes: true };
const wide = computeLayout({ width: 1200, scale: 1, show });
const narrow = computeLayout({ width: 380, scale: 1, show });
const WINDOW = { lo: 0, hi: 48 };
const DOMAIN = { lo: 96_000, hi: 98_000 };
const at = (patch: Partial<Cursor>): Cursor => ({ region: "main", col: 10, price: 97_000, source: "pointer", ...patch });

describe("十字光标", () => {
  it("宽屏：竖线穿过时间泳道，横线贯穿剖面泳道", () => {
    const cross = crosshairOf(at({}), wide, WINDOW, DOMAIN);
    expect(cross.time).toMatchObject({ y1: wide.main.y, y2: wide.time.y });
    expect(cross.time!.x).toBeCloseTo((10.5 / 48) * wide.main.width, 6);
    expect(cross.prices).toEqual([
      { y: wide.main.y + wide.main.height / 2, x1: 0, x2: 1200, axisX: wide.axis.x },
    ]);
  });

  it("窄屏：主画布与堆叠剖面各一条横线，价位相同", () => {
    const { prices } = crosshairOf(at({}), narrow, WINDOW, DOMAIN);
    expect(prices).toHaveLength(2);
    expect(prices[1]!.y).toBeCloseTo(narrow.liq!.y + narrow.liq!.height / 2, 6);
  });

  it("视野外的列与价格不画线；边缘的时间标签往里收", () => {
    const outside = crosshairOf(at({ col: 40, price: 99_000 }), wide, { lo: 0, hi: 20 }, DOMAIN);
    expect(outside).toEqual({ time: null, prices: [] });
    expect(crosshairOf(at({ col: null, price: null }), wide, WINDOW, DOMAIN)).toEqual({ time: null, prices: [] });
    const { main } = wide;
    const first = crosshairOf(at({ col: 0 }), wide, WINDOW, DOMAIN).time!;
    const last = crosshairOf(at({ col: 47 }), wide, WINDOW, DOMAIN).time!;
    expect(first.labelX - first.labelHalf).toBeCloseTo(main.x, 6);
    expect(last.labelX + last.labelHalf).toBeCloseTo(main.x + main.width, 6);
  });
});

describe("明细框", () => {
  it("在光标对侧", () => {
    expect(tipBox(at({ col: 2 }), wide, WINDOW).x).toBeGreaterThan(wide.main.width / 2);
    expect(tipBox(at({ col: 45 }), wide, WINDOW).x).toBe(8);
  });

  it("看右侧剖面时靠右紧邻剖面；窄屏看剖面时放在剖面区", () => {
    const profile = tipBox(at({ region: "pos", col: null }), wide, WINDOW);
    expect(profile.x + profile.width).toBe(wide.main.width - 8);
    expect(tipBox(at({ region: "liq", col: null }), narrow, WINDOW).y).toBe(narrow.liq!.y + 8);
    expect(tipBox(at({ region: "pos", col: null }), narrow, WINDOW).x).toBe(8);
    const box = tipBox(at({ col: 2 }), narrow, WINDOW);
    expect(box.width).toBeLessThanOrEqual(narrow.main.width - 16);
  });
});

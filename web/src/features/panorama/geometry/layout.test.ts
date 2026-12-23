import { describe, expect, it } from "vitest";

import { computeLayout, halves, priceRectOf, regionAt } from "./layout.ts";
import type { StageLayout } from "./layout.ts";
import type { Rect } from "./scale.ts";

const ALL = { liq: true, pos: true, lanes: true };

function rects(layout: StageLayout): readonly Rect[] {
  const { main, axis, liq, pos, profileAxis, lanes, time } = layout;
  return [main, axis, liq, pos, profileAxis, lanes?.cvd, lanes?.oi, lanes?.flow, time].filter(
    (rect): rect is Rect => rect !== null && rect !== undefined,
  );
}

function overlap(a: Rect, b: Rect): boolean {
  return a.x < b.x + b.width && b.x < a.x + a.width && a.y < b.y + b.height && b.y < a.y + a.height;
}

function expectTidy(layout: StageLayout): void {
  const all = rects(layout);
  all.forEach((rect, index) => {
    expect(rect.x).toBeGreaterThanOrEqual(0);
    expect(rect.x + rect.width).toBeLessThanOrEqual(layout.width + 0.001);
    expect(rect.y + rect.height).toBeLessThanOrEqual(layout.height + 0.001);
    for (const other of all.slice(index + 1)) expect(overlap(rect, other)).toBe(false);
  });
}

describe("画布分区", () => {
  it.each([320, 480, 719, 720, 1024, 1400])("宽 %s 时各分区互不重叠、不越界", (width) => {
    for (const scale of [0.92, 1, 1.23]) expectTidy(computeLayout({ width, scale, show: ALL }));
  });

  it("宽屏：剖面泳道与主画布共用价格轴（上下对齐）", () => {
    const layout = computeLayout({ width: 1200, scale: 1, show: ALL });
    expect(layout.narrow).toBe(false);
    expect(layout.profileAxis).toBeNull();
    for (const rect of [layout.liq!, layout.pos!, layout.axis]) {
      expect([rect.y, rect.height]).toEqual([layout.main.y, layout.main.height]);
    }
    const { cvd, oi, flow } = layout.lanes!;
    for (const lane of [cvd, oi, flow]) {
      expect([lane.x, lane.width]).toEqual([layout.main.x, layout.main.width]);
    }
  });

  it("窄屏：剖面泳道堆叠到时间轴下方，自带价格轴", () => {
    const layout = computeLayout({ width: 390, scale: 1, show: ALL });
    expect(layout.narrow).toBe(true);
    expect(layout.liq!.y).toBeGreaterThan(layout.time.y + layout.time.height);
    expect(layout.profileAxis).toMatchObject({ y: layout.liq!.y, height: layout.liq!.height });
    expect(layout.main.width).toBeGreaterThan(300);
  });

  it("关掉的泳道把空间还给主画布", () => {
    const full = computeLayout({ width: 1200, scale: 1, show: ALL });
    const noPos = computeLayout({ width: 1200, scale: 1, show: { ...ALL, pos: false } });
    const noLiq = computeLayout({ width: 1200, scale: 1, show: { ...ALL, liq: false } });
    const bare = computeLayout({ width: 1200, scale: 1, show: { liq: false, pos: false, lanes: false } });
    expect(noPos.main.width).toBeGreaterThan(full.main.width);
    expect(noLiq.pos!.x).toBe(noPos.liq!.x);
    expect(bare.lanes).toBeNull();
    expect(bare.height).toBeLessThan(full.height);
    const narrow = computeLayout({ width: 390, scale: 1, show: { ...ALL, liq: false, pos: false } });
    expect(narrow.profileAxis).toBeNull();
    const one = computeLayout({ width: 390, scale: 1, show: { ...ALL, liq: false } });
    expect(one.pos).toMatchObject({ x: 0, width: one.main.width });
  });

  it("容器小得离谱时按最小宽度排", () => {
    expect(computeLayout({ width: 0, scale: 1, show: ALL }).width).toBe(280);
  });
});

describe("分区命中", () => {
  const layout = computeLayout({ width: 1200, scale: 1, show: ALL });
  const center = (rect: Rect): [number, number] => [rect.x + rect.width / 2, rect.y + rect.height / 2];

  it("每个分区的中心命中自己，空白处为 null", () => {
    expect(regionAt(layout, ...center(layout.main))).toBe("main");
    expect(regionAt(layout, ...center(layout.axis))).toBe("axis");
    expect(regionAt(layout, ...center(layout.liq!))).toBe("liq");
    expect(regionAt(layout, ...center(layout.pos!))).toBe("pos");
    expect(regionAt(layout, ...center(layout.lanes!.cvd))).toBe("cvd");
    expect(regionAt(layout, ...center(layout.lanes!.oi))).toBe("oi");
    expect(regionAt(layout, ...center(layout.lanes!.flow))).toBe("flow");
    expect(regionAt(layout, 5, 5)).toBeNull();
  });

  it("只有带价格含义的分区给出价格轴矩形", () => {
    expect(priceRectOf(layout, "axis")).toBe(layout.main);
    expect(priceRectOf(layout, "liq")).toBe(layout.liq);
    expect(priceRectOf(layout, "pos")).toBe(layout.pos);
    expect(priceRectOf(layout, "cvd")).toBeNull();
    expect(priceRectOf(layout, null)).toBeNull();
  });

  it("halves 平分并留缝", () => {
    const [left, right] = halves({ x: 100, y: 0, width: 110, height: 9 }, 10);
    expect(left).toEqual({ x: 100, y: 0, width: 50, height: 9 });
    expect(right).toEqual({ x: 160, y: 0, width: 50, height: 9 });
  });
});

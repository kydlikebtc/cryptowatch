import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { collectStructures, markerPath, placeLines, placeMarkers } from "./structures.ts";

const ladder = blockFixture("ladder").payload;
const chain = blockFixture("chain_ladder").payload;
const view = blockFixture("panorama").payload.views[5]!;
const RECT = { x: 0, y: 20, width: 840, height: 420 };
const DOMAIN = { lo: 92_000, hi: 102_000 };
const NONE: ReadonlySet<string> = new Set();
const set = collectStructures([ladder, chain]);

describe("拼接梯度块", () => {
  it("两块都在时类别与条目相加，键不重复", () => {
    expect(set.upcoming).toHaveLength(ladder.upcoming.length + chain.upcoming.length);
    expect(set.past).toHaveLength(ladder.past.length + chain.past.length);
    const keys = [...set.upcoming, ...set.past].map((entry) => entry.key);
    expect(new Set(keys).size).toBe(keys.length);
    expect(set.categories.map((category) => category.id)).toEqual(
      [...ladder.categories, ...chain.categories].map((category) => category.id),
    );
  });

  it("只有一块、一块都没有时照样可用", () => {
    expect(collectStructures([chain]).categories).toHaveLength(chain.categories.length);
    expect(collectStructures([])).toEqual({ categories: [], upcoming: [], past: [] });
  });

  it("模型 / 估算类别带标记；色标序号按各自一侧编号", () => {
    const estimates = set.categories.filter((category) => category.estimate).map((category) => category.id);
    expect(estimates).toEqual(["liq_est", "liq_est_swept", "cex_batch"]);
    const past = set.categories.filter((category) => category.side === "past");
    expect(past.map((category) => category.index)).toEqual(past.map((_, index) => index));
    expect(set.categories.reduce((sum, category) => sum + category.count, 0)).toBe(
      set.upcoming.length + set.past.length,
    );
  });

  it("重复的类别只留第一个；类别未登记的条目丢弃", () => {
    const orphan = { ...ladder, upcoming: [{ ...ladder.upcoming[0]!, cat: "ghost" }], past: [] };
    const merged = collectStructures([orphan, ladder]);
    expect(merged.categories).toHaveLength(ladder.categories.length);
    expect(merged.upcoming).toHaveLength(ladder.upcoming.length);
  });
});

describe("结构线", () => {
  it("只画视野内的，视野外的只计数", () => {
    const { lines, outside } = placeLines({ items: set.upcoming, off: NONE, domain: DOMAIN, rect: RECT });
    const inside = set.upcoming.filter(({ item }) => item.price > DOMAIN.lo && item.price < DOMAIN.hi).length;
    expect(outside).toBe(set.upcoming.length - inside);
    expect(lines).toHaveLength(Math.min(inside, PANORAMA_CONFIG.marks.maxLines));
    expect(inside).toBeGreaterThan(0);
    expect(outside).toBeGreaterThan(0);
    for (const line of lines) {
      expect(line.y).toBeGreaterThan(RECT.y);
      expect(line.y).toBeLessThan(RECT.y + RECT.height);
    }
  });

  it("标签互不重叠，优先级最高的一定有标签", () => {
    const { lines } = placeLines({ items: set.upcoming, off: NONE, domain: DOMAIN, rect: RECT });
    const ys = lines.filter((line) => line.labelled).map((line) => line.y);
    const sorted = [...ys].sort((a, b) => a - b);
    sorted.slice(1).forEach((y, index) => {
      expect(y - sorted[index]!).toBeGreaterThanOrEqual(13);
    });
    expect(lines[0]!.labelled).toBe(true);
    expect(ys.length).toBeLessThan(lines.length);
  });

  it("关掉的类别不画也不计数；条数有上限", () => {
    const off = new Set(set.categories.map((category) => category.id));
    expect(placeLines({ items: set.upcoming, off, domain: DOMAIN, rect: RECT })).toEqual({ lines: [], outside: 0 });
    const many = Array.from({ length: 200 }, (_, index) => ({ ...set.upcoming[0]!, key: `x${index}` }));
    const wide = { lo: 0, hi: 1e9 };
    expect(placeLines({ items: many, off: NONE, domain: wide, rect: RECT }).lines).toHaveLength(60);
  });
});

describe("已发生标记", () => {
  const window = { lo: 0, hi: view.cols };
  const base = { items: set.past, off: NONE, domain: DOMAIN, rect: RECT, window, view };

  it("按时刻与价位定位，窗口外的不画", () => {
    const markers = placeMarkers(base);
    expect(markers.length).toBeGreaterThan(5);
    for (const marker of markers) {
      expect(marker.x).toBeGreaterThanOrEqual(0);
      expect(marker.x).toBeLessThanOrEqual(RECT.width);
    }
    expect(placeMarkers({ ...base, window: { lo: 0, hi: 0.001 } }).length).toBeLessThan(markers.length);
  });

  it("没有时刻的条目不画；没有方向的按无方向画", () => {
    const [first] = set.past;
    const item = { ...first!.item, time_ms: null };
    expect(placeMarkers({ ...base, items: [{ ...first!, item }] })).toEqual([]);
    const flat = { ...first!.item, time_ms: view.start_ms + 1, price: 97_000, dir: null };
    expect(placeMarkers({ ...base, items: [{ ...first!, item: flat }] })[0]!.dir).toBe(0);
    const off = new Set(set.categories.map((category) => category.id));
    expect(placeMarkers({ ...base, off })).toEqual([]);
  });

  it("三种方向的形状各不相同", () => {
    expect(new Set([markerPath(1, 4), markerPath(0, 4), markerPath(-1, 4)]).size).toBe(3);
  });
});

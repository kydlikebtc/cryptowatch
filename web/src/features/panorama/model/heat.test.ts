import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import {
  bubbles,
  cellBox,
  cellStep,
  drawnHeat,
  heatCells,
  heatLevel,
  heatRects,
  heatRef,
  levelFloors,
  mergeCells,
  mergeCount,
} from "./heat.ts";
import type { HeatGeometry } from "./heat.ts";

const views = blockFixture("panorama").payload.views;
const RECT = { x: 0, y: 0, width: 480, height: 400 };
const GEO: HeatGeometry = {
  window: { lo: 0, hi: 48 },
  domain: { lo: 96_000, hi: 98_000 },
  rect: RECT,
  binUsd: 250,
  step: { cols: 1, bins: 1 },
};

describe("单元归一", () => {
  it("四种图层都换成同一种单元；没有数据的层为 null", () => {
    const view = views[3]!;
    expect(heatCells(view, "net")).toHaveLength(view.net!.cells.length);
    expect(heatCells(view, "quad")![0]!.values).toHaveLength(4);
    expect(heatCells(view, "hl")![0]!.values).toHaveLength(4);
    expect(heatCells(views[0]!, "quad")).toBeNull();
    expect(heatCells({ ...view, net: null }, "net")).toBeNull();
    expect(heatCells({ ...view, big: null }, "big")).toBeNull();
  });

  it("大额成交同一格的多个档位相加，保留最高档位", () => {
    const big = {
      tiers_usd: [100_000, 500_000, 1_000_000] as [number, number, number],
      since_ms: 1,
      cells: [
        [3, 97_000, 1, 2, 5],
        [3, 97_000, 3, 10, 0],
        [4, 97_000, 2, 1, 1],
      ] as [number, number, number, number, number][],
    };
    expect(heatCells({ ...views[3]!, big }, "big")).toEqual([
      { col: 3, px: 97_000, values: [12, 5, 3] },
      { col: 4, px: 97_000, values: [1, 1, 2] },
    ]);
  });
});

describe("抽稀", () => {
  it.each([
    [10, 1],
    [3, 1],
    [2, 2],
    [1, 5],
    [0.4, 10],
    [0.1, 50],
    [0, 1],
  ])("单元 %s 像素 → 合并 %s 个", (px, count) => {
    expect(mergeCount(px, 3)).toBe(count);
  });

  it("步长按屏幕尺寸定", () => {
    expect(cellStep({ lo: 0, hi: 84 }, { lo: 90_000, hi: 100_000 }, RECT, 500)).toEqual({ cols: 1, bins: 1 });
    expect(cellStep({ lo: 0, hi: 84 }, { lo: 60_000, hi: 140_000 }, { ...RECT, width: 100 }, 200)).toEqual({
      cols: 5,
      bins: 5,
    });
  });

  it("合并后总量不变，档位取最大", () => {
    const cells = [
      { col: 0, px: 97_000, values: [1, 2, 3] },
      { col: 1, px: 97_250, values: [4, 5, 1] },
      { col: 2, px: 97_000, values: [7, 0, 2] },
    ];
    expect(mergeCells(cells, { cols: 2, bins: 2 }, 250, "big")).toEqual([
      { col: 0, px: 97_000, values: [5, 7, 3] },
      { col: 2, px: 97_000, values: [7, 0, 2] },
    ]);
    const net = heatCells(views[5]!, "net")!;
    const merged = mergeCells(net, { cols: 5, bins: 2 }, 500, "net");
    const sum = (list: typeof net): number => list.reduce((acc, cell) => acc + cell.values[0]!, 0);
    expect(merged.length).toBeLessThan(net.length);
    expect(sum(merged)).toBeCloseTo(sum(net), 6);
    expect(mergeCells(net, { cols: 1, bins: 1 }, 500, "net")).toBe(net);
  });
});

describe("色阶", () => {
  it("满色取高分位，零单元不参与；全零为 null", () => {
    const cells = [0, 0, 1, 2, 3, 4, 1000].map((value, col) => ({ col, px: 1, values: [value] }));
    expect(heatRef(cells, "net")!).toBeLessThan(1000);
    expect(heatRef(cells.slice(0, 2), "net")).toBeNull();
    expect(heatRef([{ col: 0, px: 1, values: [1, 2, 0, 4] }], "quad")).toBe(4);
    expect(heatRef([{ col: 0, px: 1, values: [9, 2, 3] }], "big")).toBe(9);
  });

  it("有量至少一级、封顶、与符号无关", () => {
    expect(heatLevel(0, 100, 5)).toBe(0);
    expect(heatLevel(0.0001, 100, 5)).toBe(1);
    expect(heatLevel(-100, 100, 5)).toBe(5);
    expect(heatLevel(9_999, 100, 5)).toBe(5);
    expect(heatLevel(5, null, 5)).toBe(0);
  });

  it("levelFloors 与 heatLevel 的分界一致", () => {
    const floors = levelFloors(200, 5);
    expect(floors[0]).toBe(0);
    floors.slice(1).forEach((floor, index) => {
      expect(heatLevel(floor, 200, 5)).toBe(index + 1);
      expect(heatLevel(floor * 1.001, 200, 5)).toBe(index + 2);
    });
  });
});

describe("单元 → 矩形", () => {
  it("视野外的单元不画，视野内的落在正确位置", () => {
    expect(cellBox({ col: 48, px: 97_000 }, GEO)).toBeNull();
    expect(cellBox({ col: 5, px: 98_000 }, GEO)).toBeNull();
    expect(cellBox({ col: 5, px: 95_750 }, GEO)).toBeNull();
    expect(cellBox({ col: 5, px: 97_000 }, GEO)).toEqual({ x: 50, y: 150, width: 9, height: 49 });
  });

  it("净量：买卖颜色之外还有上 / 下缘亮线", () => {
    const cells = [
      { col: 0, px: 97_000, values: [8] },
      { col: 1, px: 97_000, values: [-8] },
      { col: 2, px: 97_000, values: [0] },
    ];
    const rects = heatRects(cells, "net", 8, GEO);
    expect(rects.map((rect) => [rect.tone, rect.edge, rect.level])).toEqual([
      ["up", "top", 5],
      ["down", "bottom", 5],
    ]);
    const flat = heatRects(cells, "net", 8, { ...GEO, domain: { lo: 60_000, hi: 140_000 } });
    expect(flat.every((rect) => rect.edge === null)).toBe(true);
  });

  it("四象限：左多右空，实心为开、空心为平，高度按量分", () => {
    const rects = heatRects([{ col: 2, px: 97_000, values: [3, 1, 0, 4] }], "quad", 4, GEO);
    expect(rects).toHaveLength(3);
    const [longSub, longAdd, shortSub] = rects;
    expect(longSub).toMatchObject({ tone: "up", hollow: true });
    expect(longAdd).toMatchObject({ tone: "up", hollow: false });
    expect(longAdd!.height).toBeGreaterThan(longSub!.height * 2);
    expect(shortSub).toMatchObject({ tone: "down", hollow: true, height: 49 });
    expect(shortSub!.x).toBeGreaterThan(longAdd!.x);
  });

  it("单元窄到分不开时只画量大的一侧", () => {
    const geo = { ...GEO, rect: { ...RECT, width: 144 } };
    const rects = heatRects([{ col: 2, px: 97_000, values: [1, 0, 6, 0] }], "hl", 6, geo);
    expect(rects.map((rect) => rect.tone)).toEqual(["down"]);
    const long = heatRects([{ col: 2, px: 97_000, values: [6, 0, 1, 0] }], "hl", 6, geo);
    expect(long.map((rect) => rect.tone)).toEqual(["up"]);
  });
});

describe("大额成交气泡", () => {
  it("上买下卖，面积与量成正比，有下限与上限", () => {
    const cells = [
      { col: 1, px: 97_000, values: [100, 25, 3] },
      { col: 2, px: 97_000, values: [0.001, 0, 1] },
      { col: 3, px: 97_000, values: [900, 0, 1] },
      { col: 99, px: 97_000, values: [900, 0, 1] },
      { col: 4, px: 97_000, values: [0, 0, 1] },
    ];
    const list = bubbles(cells, 100, GEO);
    expect(list).toHaveLength(3);
    expect(list[0]!.buyR / list[0]!.sellR).toBeCloseTo(2, 6);
    expect(list[1]).toMatchObject({ buyR: 2, sellR: 0 });
    expect(list[2]!.buyR).toBe(13);
    expect(bubbles(cells, null, GEO)).toEqual([]);
  });
});

describe("合并后的满色基准", () => {
  const view = views[5]!;
  const cells = heatCells(view, "net")!;
  const heat = { kind: "net" as const, cells, ref: heatRef(cells, "net") };
  const share = (drawn: { readonly cells: typeof cells | null; readonly ref: number | null }): number =>
    drawn.cells!.filter((cell) => heatLevel(cell.values[0]!, drawn.ref, 5) === 5).length / drawn.cells!.length;

  it("不用合并时原样返回；合并后按合并的单元重算基准，满色占比不会涨上去", () => {
    expect(drawnHeat(heat, { cols: 1, bins: 1 }, view.bin_usd)).toEqual({ ...heat, step: { cols: 1, bins: 1 } });
    const drawn = drawnHeat(heat, { cols: 2, bins: 2 }, view.bin_usd);
    expect(drawn.ref).toBe(heatRef(drawn.cells!, "net"));
    expect(drawn.ref!).toBeGreaterThan(heat.ref!);
    expect(share(drawn)).toBeLessThan(share({ ...drawn, ref: heat.ref }));
  });

  it("没有数据的层照旧是空的", () => {
    const none = { kind: "net" as const, cells: null, ref: null };
    expect(drawnHeat(none, { cols: 2, bins: 1 }, 500)).toEqual({ ...none, step: { cols: 2, bins: 1 } });
  });
});

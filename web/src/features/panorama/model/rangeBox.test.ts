import { describe, expect, it } from "vitest";

import { blockFixture, p6Fixture } from "../../../test/fixtures.ts";
import { placeBoxes, rangeBoxText, rangeBoxes } from "./rangeBox.ts";
import type { RangeBox } from "./rangeBox.ts";

const base = blockFixture("range").payload;
const both = p6Fixture("range").payload;
const names = (boxes: readonly RangeBox[]) => boxes.map((box) => `${box.frame}${box.broken ? "-prev" : ""}`);

describe("取哪些箱体", () => {
  it("四种开关：1H / 4H / 双 / 关；每个周期带上已破位的上一个", () => {
    expect(names(rangeBoxes(both, "1h"))).toEqual(["1h-prev", "1h"]);
    expect(names(rangeBoxes(both, "4h"))).toEqual(["4h-prev", "4h"]);
    expect(names(rangeBoxes(both, "both"))).toEqual(["4h-prev", "4h", "1h-prev", "1h"]);
    expect(rangeBoxes(both, "off")).toEqual([]);
  });

  it("现在没有成立的箱体时只剩上一个，并在图例写明", () => {
    expect(names(rangeBoxes(base, "1h"))).toEqual(["1h-prev"]);
    expect(rangeBoxText(base, "both")).toMatch(/；1H 现在没有成立的箱体$/);
    expect(rangeBoxText(both, "both")).not.toContain("没有成立");
  });

  it("没有数据、也没有上一个时都不画", () => {
    expect(rangeBoxes(null, "both")).toEqual([]);
    expect(rangeBoxText(null, "both")).not.toContain("没有成立");
    const empty = { ...base, range_1h: { ...base.range_1h, prev_range: null } };
    expect(rangeBoxes(empty, "1h")).toEqual([]);
  });

  it("上下沿与起止时刻原样取自数据块", () => {
    const { start_ms: startMs, high, low, prev_range: prev } = both.range_1h;
    expect(rangeBoxes(both, "1h")).toEqual([
      { frame: "1h", broken: true, startMs: prev!.start_ms, endMs: prev!.end_ms, high: prev!.high, low: prev!.low },
      { frame: "1h", broken: false, startMs, endMs: null, high, low },
    ]);
  });
});

describe("摆放", () => {
  const RECT = { x: 10, y: 0, width: 400, height: 200 };
  const input = { domain: { lo: 90, hi: 110 }, window: { lo: 0, hi: 40 }, rect: RECT, view: { start_ms: 0, col_ms: 60 } };
  const box: RangeBox = { frame: "1h", broken: false, startMs: 600, endMs: null, high: 105, low: 95 };
  const place = (patch: Partial<RangeBox>) => placeBoxes({ ...input, boxes: [{ ...box, ...patch }] });

  it("当前箱体从起点画到时间轴右端；右边没有边线，因为它还没结束", () => {
    const [placed] = place({});
    expect(placed).toMatchObject({ x: 110, y: 50, width: 300, height: 100, key: "1h:now" });
    expect(placed!.edges).toEqual([
      [110, 50, 410, 50],
      [110, 150, 410, 150],
      [110, 50, 110, 150],
    ]);
    expect(placed!.label!.text).toBe("1H 箱体 95 – 105");
  });

  it("起点早于左边界时裁到边界，且不画那条假的左边线", () => {
    const [placed] = place({ startMs: -6_000 });
    expect(placed).toMatchObject({ x: 10, width: 400 });
    expect(placed!.edges).toHaveLength(2);
  });

  it("起点刚好在左边界上：不算被裁，也不超出画布", () => {
    expect(place({ startMs: 0 })[0]).toMatchObject({ x: 10, width: 400 });
  });

  it("上一个箱体在破位那一刻结束，标签写明；上下沿超出视野时裁掉", () => {
    const [placed] = place({ broken: true, endMs: 1_800, high: 130 });
    expect(placed).toMatchObject({ x: 110, y: 0, width: 200, height: 150, key: "1h:prev" });
    expect(placed!.edges).toHaveLength(3);
    expect(placed!.label!.text).toBe("上一个 1H 箱体 95 – 130");
  });

  it("完全在视野外（含刚好贴着边）的不画；太窄时不放标签", () => {
    for (const patch of [{ startMs: 2_400 }, { startMs: -600, endMs: 0 }, { low: 110, high: 120 }, { low: 80, high: 90 }]) {
      expect(place(patch)).toEqual([]);
    }
    expect(place({ startMs: 1_800 })[0]!.label).toBeNull();
  });

  it("两个周期重叠时标签一个贴上沿、一个贴下沿", () => {
    const [four, one] = placeBoxes({ ...input, boxes: [{ ...box, frame: "4h" }, box] });
    expect(one!.label!.y - four!.label!.y).toBeGreaterThan(50);
  });
});

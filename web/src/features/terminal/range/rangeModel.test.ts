import { describe, expect, it } from "vitest";

import type { RangeInfo } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { activeBox, barGeometry, boxLevels, boxPosition, durationGeometry, durationSummary,
  fmtBoxHours,
  usablePrice,
} from "./rangeModel.ts";

const { range_4h: R4, range_1h: R1 } = blockFixture("range").payload;
const BOX = activeBox(R4)!;

describe("fmtBoxHours", () => {
  it("一律按小时写，不换算成天", () => {
    expect(fmtBoxHours(76)).toBe("76 小时");
    expect(fmtBoxHours(49.14)).toBe("49 小时");
    expect(fmtBoxHours(0.4)).toBe("不足 1 小时");
    expect(fmtBoxHours(null)).toBe("—");
  });

  it("向下取整：与按真实值判的阈值（黄金窗口 8–24 小时）和服务端的上下文行说法一致（评审 U-11）", () => {
    expect(fmtBoxHours(7.6)).toBe("7 小时"); // 还没到 8 小时，旁边写着「不在黄金窗口」
    expect(fmtBoxHours(24.4)).toBe("24 小时");
    expect(fmtBoxHours(5.6)).toBe("5 小时");
    expect(fmtBoxHours(0.99)).toBe("不足 1 小时");
    expect(fmtBoxHours(1)).toBe("1 小时");
  });
});

describe("usablePrice", () => {
  it("只有实时的价格才拿来现算；延迟的或没有的都当作没有（评审 U-4）", () => {
    expect(usablePrice({ price: 97_000, freshness: "live" })).toBe(97_000);
    expect(usablePrice({ price: 97_000, freshness: "delayed" })).toBeNull();
    expect(usablePrice({ price: null, freshness: "none" })).toBeNull();
  });
});

describe("activeBox", () => {
  it("有箱体时取出边沿与箱宽；无箱体或字段缺失时为 null", () => {
    expect(BOX).toMatchObject({ high: 98_600, low: 95_800, width: 2_800, vah: 98_050, poc: 97_350, val: 96_500 });
    expect(activeBox(R1)).toBeNull();
    expect(activeBox({ ...R4, high: null })).toBeNull();
    // 上下沿颠倒的坏数据不画，免得位置条算出负宽度。
    expect(activeBox({ ...R4, high: 95_000 })).toBeNull();
  });
});

describe("boxLevels · 五价位与距现价", () => {
  it("自上而下：上沿 / VAH / POC / VAL / 下沿，各带距现价百分比", () => {
    const levels = boxLevels(BOX, 97_412.5);
    expect(levels.map((l) => [l.label, l.price])).toEqual([
      ["上沿", 98_600],
      ["VAH", 98_050],
      ["POC", 97_350],
      ["VAL", 96_500],
      ["下沿", 95_800],
    ]);
    expect(levels[0]!.distPct).toBeCloseTo(1.219, 3);
    expect(levels[4]!.distPct).toBeCloseTo(-1.655, 3);
  });

  it("没有现价时距离为 null；缺成交量分布时对应价位为 null", () => {
    expect(boxLevels(BOX, null).every((l) => l.distPct === null)).toBe(true);
    const bare = activeBox({ ...R4, vah: null, poc: null, val: null })!;
    expect(boxLevels(bare, 97_000).map((l) => l.price)).toEqual([98_600, null, null, null, 95_800]);
  });
});

describe("boxPosition · 现价在箱内的位置", () => {
  it("有实时价时按契约里的定义现算：(price − low) ÷ 箱宽 × 100", () => {
    const position = boxPosition(R4, BOX, 97_412.5)!;
    expect(position.pct).toBeCloseTo(57.589, 3);
    expect(position).toMatchObject({ state: "inside", live: true });
  });

  it.each([
    [98_700, "outside_high"],
    [98_300, "above_vah"],
    [98_050, "inside"],
    [96_500, "inside"],
    [96_000, "below_val"],
    [95_700, "outside_low"],
  ] as const)("现价 %d → %s", (price, state) => {
    expect(boxPosition(R4, BOX, price)!.state).toBe(state);
  });

  it("探出箱外时百分比可以小于 0 或大于 100", () => {
    expect(boxPosition(R4, BOX, 99_300)!.pct).toBeCloseTo(125, 6);
    expect(boxPosition(R4, BOX, 95_100)!.pct).toBeCloseTo(-25, 6);
  });

  it("缺成交量分布时箱内不再细分（null），箱外仍能判断", () => {
    const info: RangeInfo = { ...R4, vah: null, val: null };
    const bare = activeBox(info)!;
    expect(boxPosition(info, bare, 97_000)!.state).toBeNull();
    expect(boxPosition(info, bare, 99_000)!.state).toBe("outside_high");
  });

  it("没有实时价时退回块里生成时刻的读数；块里也没有就是 null", () => {
    expect(boxPosition(R4, BOX, null)).toEqual({ pct: 57.59, state: "inside", live: false });
    expect(boxPosition({ ...R4, pos_range_pct: null }, BOX, null)).toBeNull();
  });
});

describe("barGeometry · 位置条", () => {
  it("两侧各留 overflowPct 画探出箱外的现价；价值区与 POC 按箱内比例落位", () => {
    const geo = barGeometry(BOX, boxPosition(R4, BOX, 97_200), 25);
    // 横轴覆盖 −25% … 125%，共 150 个单位：箱体占中间的 100。
    expect(geo.boxX0).toBeCloseTo(16.667, 3);
    expect(geo.boxX1).toBeCloseTo(83.333, 3);
    expect(geo.midX).toBeCloseTo(50, 6);
    expect(geo.marker).toEqual({ x: 50, clamped: null });
    expect(geo.value!.x0).toBeCloseTo(16.667 + (700 / 2800) * 66.667, 2);
    expect(geo.value!.x1).toBeCloseTo(16.667 + (2250 / 2800) * 66.667, 2);
    expect(geo.pocX).toBeCloseTo(16.667 + (1550 / 2800) * 66.667, 2);
  });

  it("探出很远时贴边并标出方向，不会画到条外面", () => {
    expect(barGeometry(BOX, boxPosition(R4, BOX, 110_000), 25).marker).toEqual({ x: 100, clamped: "high" });
    expect(barGeometry(BOX, boxPosition(R4, BOX, 80_000), 25).marker).toEqual({ x: 0, clamped: "low" });
  });

  it("没有位置或缺成交量分布时对应部分为 null", () => {
    const bare = activeBox({ ...R4, vah: null, poc: null, val: null })!;
    const geo = barGeometry(bare, null, 25);
    expect(geo).toMatchObject({ marker: null, value: null, pocX: null });
  });
});

describe("durationGeometry / durationSummary · 持续时间对比历史", () => {
  it("横轴取到「历史最长」与「当前」中较大者，区间、中位数、当前各有落点", () => {
    const geo = durationGeometry(R4.duration_stats)!;
    expect(geo.maxH).toBe(76);
    expect(geo.band).toEqual({ x0: (28 / 76) * 100, x1: 100 });
    expect(geo.medianX).toBeCloseTo((44 / 76) * 100, 6);
    expect(geo.curX).toBeCloseTo((54 / 76) * 100, 6);
  });

  it("当前已超过历史最长时横轴延伸到当前", () => {
    const geo = durationGeometry({ ...R4.duration_stats, cur_h: 100 })!;
    expect(geo.maxH).toBe(100);
    expect(geo.curX).toBe(100);
    expect(geo.band.x1).toBe(76);
  });

  it("没有历史样本时不画", () => {
    const empty = {
      n: 0,
      cur_h: 3,
      median_h: null,
      mean_h: null,
      min_h: null,
      max_h: null,
      vs_med_pct: null,
      verdict: null,
    };
    expect(durationGeometry(empty)).toBeNull();
    expect(durationSummary(empty)).toEqual({ history: "还没有已结束的箱体可以对比", versus: null, verdict: null });
  });

  it("结论来自数据；样本太少服务端不下结论时如实说明", () => {
    expect(durationSummary(R4.duration_stats)).toEqual({
      history: "历史 7 个箱体：中位 44 小时，最短 28 小时，最长 76 小时",
      versus: "比历史中位数长 22.7%",
      verdict: "已超过历史中位数，箱体偏成熟",
    });
    const few = { ...R4.duration_stats, n: 3, verdict: null, vs_med_pct: -40 };
    expect(durationSummary(few)).toMatchObject({
      versus: "比历史中位数短 40.0%",
      verdict: "历史样本只有 3 个，暂不下结论",
    });
    // 无箱体：只有历史分布，没有「当前」可比。
    expect(durationSummary(R1.duration_stats)).toEqual({
      history: "历史 9 个箱体：中位 24 小时，最短 13 小时，最长 47 小时",
      versus: null,
      verdict: null,
    });
  });
});

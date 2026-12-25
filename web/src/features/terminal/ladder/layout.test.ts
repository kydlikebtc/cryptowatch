import { describe, expect, it } from "vitest";

import type { LadderItem } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { arrangePast, buildLadder, pickStep, selectForBucket, withinView } from "./layout.ts";
import type { LadderConfig, LadderRow } from "./layout.ts";

const CONFIG: LadderConfig = { steps: [100, 250, 500, 1000], maxSpanRows: 48, perSideMax: 5 };

function item(price: number, cat: string, priority: number, label = `${cat}@${price}`): LadderItem {
  return {
    price,
    cat,
    label,
    detail: "",
    strength: priority >= 70 ? "high" : "med",
    priority,
    side: "neutral",
    amount_m: null,
    kv: [],
    time_ms: null,
    dir: null,
  };
}

/** 已发生条目：带发生时刻与方向。 */
function pastItem(price: number, cat: string, priority: number, timeMs: number | null, label = `${cat}@${price}`): LadderItem {
  return { ...item(price, cat, priority, label), time_ms: timeMs, dir: timeMs === null ? null : 1 };
}

function buckets(rows: readonly LadderRow[]) {
  return rows.filter((row) => row.kind === "bucket");
}

describe("pickStep · 步长自适应", () => {
  it("取跨度装得下的最细步长", () => {
    expect(pickStep([97_000, 98_000], 50, CONFIG)).toBe(100);
    expect(pickStep([90_000, 100_000], 50, CONFIG)).toBe(250);
    expect(pickStep([84_100, 103_485.5], 50, CONFIG)).toBe(500);
    expect(pickStep([70_000, 110_000], 50, CONFIG)).toBe(1000);
  });

  it("跨度再大也只用最粗的一档", () => {
    expect(pickStep([20_000, 200_000], 50, CONFIG)).toBe(1000);
  });

  it("不会细于服务端的聚合桶宽；桶宽比所有候选都粗时直接用桶宽", () => {
    expect(pickStep([97_000, 98_000], 250, CONFIG)).toBe(250);
    expect(pickStep([97_000, 98_000], 2_500, CONFIG)).toBe(2_500);
  });

  it("没有价位或只有一个价位：用最细的可用步长", () => {
    expect(pickStep([], 50, CONFIG)).toBe(100);
    expect(pickStep([97_000], 50, CONFIG)).toBe(100);
  });
});

describe("selectForBucket · 每桶每侧上限与类别保底", () => {
  const entries = [
    item(100, "a", 90),
    item(101, "a", 85),
    item(102, "a", 80),
    item(103, "a", 75),
    item(104, "a", 70),
    item(105, "b", 20),
    item(106, "c", 10),
  ].map((it, index) => ({ id: `u${index}`, item: it }));

  it("先保证每个类别出一条最高优先级，再按优先级补齐", () => {
    const cell = selectForBucket(entries, 5);
    expect(cell.shown.map((e) => e.item.label)).toEqual(["a@100", "a@101", "a@102", "b@105", "c@106"]);
    expect(cell.hidden).toBe(2);
  });

  it("类别数超过上限时保留最高优先级的那些类别", () => {
    const cell = selectForBucket(entries, 2);
    expect(cell.shown.map((e) => e.item.label)).toEqual(["a@100", "b@105"]);
    expect(cell.hidden).toBe(5);
  });

  it("不足上限时全部显示，按优先级降序；同分保持原顺序", () => {
    const cell = selectForBucket(
      [
        { id: "x", item: item(1, "a", 50, "x") },
        { id: "y", item: item(2, "b", 50, "y") },
        { id: "z", item: item(3, "a", 60, "z") },
      ],
      5,
    );
    expect(cell.shown.map((e) => e.id)).toEqual(["z", "x", "y"]);
    expect(cell.hidden).toBe(0);
  });

  it("空桶", () => {
    expect(selectForBucket([], 5)).toEqual({ shown: [], hidden: 0 });
  });
});

describe("buildLadder · 排布", () => {
  it("现价行把条目分成上下两区；各区按价格从高到低", () => {
    const layout = buildLadder(
      { upcoming: [item(100_300, "a", 50), item(99_800, "a", 50), item(100_050, "b", 50)], past: [], price: 100_020, bucketUsd: 50 },
      CONFIG,
    );
    expect(layout.step).toBe(100);
    expect(layout.rows.map((row) => (row.kind === "bucket" ? `${row.zone}:${row.lo}` : row.kind))).toEqual([
      "above:100300",
      "gap",
      "above:100000",
      "price",
      "gap",
      "below:99800",
    ]);
    const priceRow = layout.rows.find((row) => row.kind === "price");
    expect(priceRow).toMatchObject({ price: 100_020 });
  });

  it("现价所在的桶被现价行一分为二：高于现价的在上，低于的在下", () => {
    const layout = buildLadder(
      { upcoming: [item(100_080, "a", 50, "上"), item(100_010, "a", 50, "下")], past: [], price: 100_020, bucketUsd: 50 },
      CONFIG,
    );
    const rows = buckets(layout.rows);
    expect(rows.map((row) => [row.zone, row.lo, row.upcoming.shown[0]!.item.label, row.containsPrice])).toEqual([
      ["above", 100_000, "上", true],
      ["below", 100_000, "下", true],
    ]);
    expect(rows[0]!.distPct).toBe(0);
  });

  it("每桶给出中间价与距现价百分比", () => {
    const layout = buildLadder(
      { upcoming: [item(101_010, "a", 50)], past: [], price: 100_000, bucketUsd: 50 },
      CONFIG,
    );
    const row = buckets(layout.rows)[0]!;
    expect(row).toMatchObject({ lo: 101_000, hi: 101_100, mid: 101_050, containsPrice: false });
    expect(row.distPct).toBeCloseTo(1.05, 6);
  });

  it("空档压缩成一行并报出跳过了多少档", () => {
    const layout = buildLadder(
      { upcoming: [item(100_950, "a", 50), item(100_450, "a", 50), item(100_350, "a", 50)], past: [], price: null, bucketUsd: 50 },
      CONFIG,
    );
    expect(layout.rows.map((row) => (row.kind === "gap" ? `gap${row.skipped}` : row.kind))).toEqual([
      "bucket",
      "gap4",
      "bucket",
      "bucket",
    ]);
  });

  it("没有现价：不出现价行，距离为 null", () => {
    const layout = buildLadder({ upcoming: [item(100_950, "a", 50)], past: [], price: null, bucketUsd: 50 }, CONFIG);
    expect(layout.rows).toHaveLength(1);
    expect(buckets(layout.rows)[0]).toMatchObject({ zone: "all", distPct: null, containsPrice: false });
  });

  it("类别开关：关掉的类别不参与排布，也不影响步长", () => {
    const input = {
      upcoming: [item(100_000, "a", 50), item(100_100, "b", 50), item(60_000, "c", 50)],
      past: [],
      price: null,
      bucketUsd: 50,
    };
    expect(buildLadder(input, CONFIG).step).toBe(1000);
    const layout = buildLadder({ ...input, enabled: new Set(["a", "b"]) }, CONFIG);
    expect(layout.step).toBe(100);
    expect(layout.total).toBe(2);
    expect(buckets(layout.rows)).toHaveLength(2);
    expect(buildLadder({ ...input, enabled: new Set<string>() }, CONFIG).rows).toEqual([]);
  });

  it("「已发生」一侧与「参考价位」一侧各自独立限额，落在同一行", () => {
    const upcoming = Array.from({ length: 7 }, (_, i) => item(100_010 + i, "a", 50 + i));
    const past = [item(100_020, "p", 50)];
    const layout = buildLadder({ upcoming, past, price: null, bucketUsd: 50 }, CONFIG);
    const row = buckets(layout.rows)[0]!;
    expect(row.upcoming.shown).toHaveLength(5);
    expect(row.upcoming.hidden).toBe(2);
    expect(row.past.shown).toHaveLength(1);
    expect(layout.hidden).toBe(2);
    expect(new Set(row.upcoming.shown.map((e) => e.id)).size).toBe(5);
  });

  it("契约夹具：两侧条目一个不丢（显示 + 折叠 = 总数），现价行只有一条", () => {
    const block = blockFixture("ladder").payload;
    const layout = buildLadder(
      { upcoming: block.upcoming, past: block.past, price: block.price, bucketUsd: block.bucket_usd },
      CONFIG,
    );
    // 两侧合计跨 19,400 美元（84,100 – 103,485.5）：250 一档装不下，500 一档在上限之内。
    expect(layout.step).toBe(500);
    const rows = buckets(layout.rows);
    const shown = rows.reduce((sum, row) => sum + row.upcoming.shown.length + row.past.shown.length, 0);
    expect(shown + layout.hidden).toBe(block.upcoming.length + block.past.length);
    expect(layout.total).toBe(block.upcoming.length + block.past.length);
    expect(layout.clipped).toBe(0);
    expect(layout.rows.filter((row) => row.kind === "price")).toHaveLength(1);
    for (const row of rows) {
      expect(row.upcoming.shown.length).toBeLessThanOrEqual(5);
      for (const entry of row.upcoming.shown) {
        expect(entry.item.price).toBeGreaterThanOrEqual(row.lo);
        expect(entry.item.price).toBeLessThan(row.hi);
      }
    }
    const los = rows.filter((row) => row.zone === "above").map((row) => row.lo);
    expect(los).toEqual([...los].sort((a, b) => b - a));
  });

  it("现价变化只移动现价行，不改变条目归属的桶", () => {
    const block = blockFixture("ladder").payload;
    const base = { upcoming: block.upcoming, past: block.past, bucketUsd: block.bucket_usd };
    const indexOfPrice = (price: number) =>
      buildLadder({ ...base, price }, CONFIG).rows.findIndex((row) => row.kind === "price");
    expect(indexOfPrice(99_900)).toBeLessThan(indexOfPrice(95_100));
  });
});

describe("withinView · 视野截断", () => {
  it("只保留现价 ±viewPct% 内的价位，边界算在内", () => {
    expect(withinView(115_000, 100_000, 15)).toBe(true);
    expect(withinView(85_000, 100_000, 15)).toBe(true);
    expect(withinView(115_000.01, 100_000, 15)).toBe(false);
    expect(withinView(84_999.99, 100_000, 15)).toBe(false);
  });

  it("没有现价或没有视野设置时不截断", () => {
    expect(withinView(1, null, 15)).toBe(true);
    expect(withinView(1, 100_000, null)).toBe(true);
  });
});

describe("buildLadder · 视野截断", () => {
  const upcoming = [item(130_000, "a", 50, "远上"), item(101_000, "a", 50, "近上"), item(60_000, "b", 50, "远下")];
  const past = [pastItem(99_000, "p", 50, 10, "近下"), pastItem(140_000, "p", 50, 20, "远过去")];
  const base = { upcoming, past, price: 100_000, bucketUsd: 50 };

  it("默认只排视野内的条目，并报出被截掉多少条；步长按视野内的跨度选", () => {
    const layout = buildLadder({ ...base, viewPct: 15 }, CONFIG);
    expect(layout.total).toBe(2);
    expect(layout.clipped).toBe(3);
    expect(layout.step).toBe(100);
    const labels = buckets(layout.rows).flatMap((row) => [...row.past.shown, ...row.upcoming.shown].map((e) => e.item.label));
    expect(labels).toEqual(["近上", "近下"]);
  });

  it("「显示全部」（viewPct 为 null）时一条不截", () => {
    const layout = buildLadder({ ...base, viewPct: null }, CONFIG);
    expect(layout.total).toBe(5);
    expect(layout.clipped).toBe(0);
    expect(layout.step).toBe(1000);
  });

  it("块刷新后前面多出一条：原有条目的 id 不变，固定的明细不会换成别的条目（评审 U-7）", () => {
    const idsOf = (input: typeof base) =>
      new Map(
        buckets(buildLadder({ ...input, viewPct: null }, CONFIG).rows)
          .flatMap((row) => [...row.upcoming.shown, ...row.past.shown])
          .map((entry) => [entry.item.label, entry.id] as const),
      );
    const before = idsOf(base);
    const added = { ...base.upcoming[0]!, label: "新冒出来的挂单墙", price: base.upcoming[0]!.price + 5_000 };
    const after = idsOf({ ...base, upcoming: [added, ...base.upcoming] });
    for (const [label, id] of before) expect(after.get(label)).toBe(id);
    expect(new Set(after.values()).size).toBe(after.size);
  });

  it("两条内容完全相同的条目仍各有各的 id", () => {
    const twin = base.upcoming[0]!;
    const layout = buildLadder({ ...base, upcoming: [twin, twin], viewPct: null }, CONFIG);
    const ids = buckets(layout.rows).flatMap((row) => row.upcoming.shown.map((entry) => entry.id));
    expect(ids).toHaveLength(2);
    expect(new Set(ids).size).toBe(2);
  });

  it("截断不改变条目的 id（悬停 / 固定的明细不会跳到别的条目上）", () => {
    const idOf = (viewPct: number | null) =>
      buckets(buildLadder({ ...base, viewPct }, CONFIG).rows)
        .flatMap((row) => row.upcoming.shown)
        .find((e) => e.item.label === "近上")!.id;
    expect(idOf(15)).toBe(idOf(null));
  });

  it("被类别开关关掉的条目不计入截断数；视野内一条都没有时行为空但截断数照报", () => {
    const layout = buildLadder({ ...base, viewPct: 15, enabled: new Set(["a"]) }, CONFIG);
    expect(layout).toMatchObject({ total: 1, clipped: 1 });
    const none = buildLadder({ ...base, viewPct: 0.1 }, CONFIG);
    expect(none.rows).toEqual([]);
    expect(none).toMatchObject({ total: 0, clipped: 5 });
  });

  it("没有现价时无从截断：全部排出来", () => {
    expect(buildLadder({ ...base, price: null, viewPct: 15 }, CONFIG)).toMatchObject({ total: 5, clipped: 0 });
  });
});

describe("arrangePast · 「已发生」一侧的排布", () => {
  const entries = [
    pastItem(100, "pivot", 60, 1_000, "旧拐点"),
    pastItem(101, "pivot", 86, 3_000, "新拐点"),
    pastItem(102, "breakout", 72, 5_000, "破位"),
    pastItem(103, "div_trap", 66, 2_000, "背离"),
    pastItem(104, "pivot", 74, null, "缺时刻"),
  ].map((it, index) => ({ id: `p${index}`, item: it }));

  it("按发生时间从近到远排；没有时刻的排最后", () => {
    const cell = arrangePast(entries, 5);
    expect(cell.shown.map((e) => e.item.label)).toEqual(["破位", "新拐点", "背离", "旧拐点", "缺时刻"]);
    expect(cell.hidden).toBe(0);
  });

  it("超过上限时保留谁仍按优先级与类别保底决定，排序仍按时间", () => {
    const cell = arrangePast(entries, 3);
    // 每个类别先出一条优先级最高的：新拐点(86)、破位(72)、背离(66)。
    expect(cell.shown.map((e) => e.item.label)).toEqual(["破位", "新拐点", "背离"]);
    expect(cell.hidden).toBe(2);
  });

  it("同一时刻保持优先级顺序；空桶", () => {
    const same = [pastItem(1, "a", 50, 7, "低"), pastItem(2, "b", 90, 7, "高")].map((it, i) => ({ id: `p${i}`, item: it }));
    expect(arrangePast(same, 5).shown.map((e) => e.item.label)).toEqual(["高", "低"]);
    expect(arrangePast([], 5)).toEqual({ shown: [], hidden: 0 });
  });

  it("buildLadder 里「已发生」一侧走的是这套排布", () => {
    const past = [pastItem(100_010, "pivot", 90, 1_000, "早"), pastItem(100_020, "breakout", 10, 9_000, "晚")];
    const row = buckets(buildLadder({ upcoming: [], past, price: null, bucketUsd: 50 }, CONFIG).rows)[0]!;
    expect(row.past.shown.map((e) => e.item.label)).toEqual(["晚", "早"]);
  });
});

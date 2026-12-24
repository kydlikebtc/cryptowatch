import { describe, expect, it } from "vitest";

import type { LadderBlock, LadderCategory, LadderItem } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { styleCategories } from "./categories.ts";
import { mergeLadders } from "./mergeLadder.ts";

const market = blockFixture("ladder").payload;
const chain = blockFixture("chain_ladder").payload;

function item(cat: string, price: number): LadderItem {
  return { ...market.upcoming[0]!, cat, price, label: `${cat}@${price}` };
}

function block(categories: readonly LadderCategory[], patch: Partial<LadderBlock> = {}): LadderBlock {
  const base = { price: 100, bucket_usd: 50, view_pct: 15, rule_version: null, upcoming: [], past: [] };
  return { ...base, categories: [...categories], ...patch };
}

describe("mergeLadders · 行情侧与链上侧拼成一份", () => {
  it("两块都在：类别与条目按「行情侧在前」拼接，一条不丢", () => {
    const merged = mergeLadders(market, chain)!;
    expect(merged.block.categories).toEqual([...market.categories, ...chain.categories]);
    expect(merged.block.upcoming).toEqual([...market.upcoming, ...chain.upcoming]);
    expect(merged.block.past).toEqual([...market.past, ...chain.past]);
    expect(merged.conflicts).toEqual([]);
  });

  it("现价、桶宽、视野以行情侧为准，行情侧没有现价时也不拿链上侧的标记价顶替", () => {
    const other = { ...chain, price: 1, bucket_usd: 999, view_pct: 3 };
    expect(mergeLadders(market, other)!.block).toMatchObject({
      price: market.price,
      bucket_usd: market.bucket_usd,
      view_pct: market.view_pct,
    });
    expect(mergeLadders({ ...market, price: null }, other)!.block.price).toBeNull();
  });

  it("只有一块时原样用它自己的（含现价、桶宽、视野）；都没有为 null", () => {
    expect(mergeLadders(market, null)!.block).toBe(market);
    expect(mergeLadders(null, chain)!.block).toBe(chain);
    expect(mergeLadders(null, null)).toBeNull();
  });

  it("记下每个类别来自哪一侧", () => {
    const { sideOf } = mergeLadders(market, chain)!;
    for (const category of market.categories) expect(sideOf.get(category.id)).toBe("market");
    for (const category of chain.categories) expect(sideOf.get(category.id)).toBe("chain");
    expect(mergeLadders(null, chain)!.sideOf.get("hl_liq")).toBe("chain");
  });

  it("类别 id 撞名（契约不允许）：保留行情侧的类别定义、条目不丢，并报出来", () => {
    const a = block([{ id: "x", name: "行情 X", side: "upcoming" }], { upcoming: [item("x", 101)] });
    const b = block(
      [
        { id: "x", name: "链上 X", side: "upcoming" },
        { id: "y", name: "链上 Y", side: "upcoming" },
      ],
      { upcoming: [item("x", 102), item("y", 103)] },
    );
    const merged = mergeLadders(a, b)!;
    expect(merged.block.categories.map((category) => category.name)).toEqual(["行情 X", "链上 Y"]);
    expect(merged.block.upcoming).toHaveLength(3);
    expect(merged.conflicts).toEqual(["x"]);
    expect(merged.sideOf.get("x")).toBe("market");
  });

  it("不改输入", () => {
    const before = JSON.stringify([market, chain]);
    mergeLadders(market, chain);
    expect(JSON.stringify([market, chain])).toBe(before);
  });
});

describe("styleCategories · 类别的色标与样式", () => {
  const merged = mergeLadders(market, chain)!;

  it("两侧各自从头取色：同一侧里颜色不重复", () => {
    const styles = styleCategories(merged.block.categories, new Set());
    for (const side of ["upcoming", "past"] as const) {
      const colors = styles.filter((style) => style.side === side).map((style) => style.color);
      expect(new Set(colors).size).toBe(colors.length);
      expect(colors[0]).toBe(0);
    }
  });

  it("一侧超过八个类别时颜色循环，不会取到不存在的色号", () => {
    const many = Array.from({ length: 10 }, (_, i) => ({ id: `c${i}`, name: `类别${i}`, side: "past" as const }));
    expect(styleCategories(many, new Set()).map((style) => style.color)).toEqual([0, 1, 2, 3, 4, 5, 6, 7, 0, 1]);
  });

  it("模型 / 估算类标出来，实测类与行情侧的不标", () => {
    const styles = styleCategories(merged.block.categories, new Set());
    const estimates = styles.filter((style) => style.estimate).map((style) => style.id);
    expect(estimates).toEqual(["liq_est", "liq_est_swept", "cex_batch"]);
  });

  it("过期的类别标出来", () => {
    const styles = styleCategories(merged.block.categories, new Set(["hl_liq"]));
    expect(styles.filter((style) => style.stale).map((style) => style.id)).toEqual(["hl_liq"]);
  });
});

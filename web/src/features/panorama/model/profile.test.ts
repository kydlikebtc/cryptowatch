import { describe, expect, it } from "vitest";

import { blockFixture } from "../../../test/fixtures.ts";
import { batchZones, costBandBars, inferBin, liqEstBars, liqEstBinUsd, liqMapBars, liveBatches } from "./profile.ts";

const hl = blockFixture("hl_positions").payload;
const liq = blockFixture("liq_est").payload;
const cex = blockFixture("cex_positions").payload;
const RECT = { x: 100, y: 0, width: 60, height: 400 };
const WIDE = { lo: 70_000, hi: 130_000 };
const TIGHT = { lo: 96_000, hi: 99_000 };

function expectInside(bars: readonly { x: number; y: number; width: number; height: number }[]): void {
  for (const bar of bars) {
    expect(bar.x).toBeGreaterThanOrEqual(RECT.x - 1e-6);
    expect(bar.x + bar.width).toBeLessThanOrEqual(RECT.x + RECT.width + 1e-6);
    expect(bar.y).toBeGreaterThanOrEqual(RECT.y - 1e-6);
    expect(bar.y).toBeLessThanOrEqual(RECT.y + RECT.height);
  }
}

describe("HL 清算地图（实测）", () => {
  it("最大的一档占满宽度，多空首尾相接不叠加", () => {
    const { bars, off } = liqMapBars(hl.liq_map!, WIDE, RECT);
    expectInside(bars);
    const rows = new Map<number, number>();
    for (const bar of bars) rows.set(bar.y, (rows.get(bar.y) ?? 0) + bar.width);
    expect(Math.max(...rows.values())).toBeCloseTo(RECT.width, 6);
    expect(off).toEqual({ above: 0, below: 0 });
  });

  it("视野外的合计单独给出，加上视野内的等于总额", () => {
    const { bins, bin_usd: binUsd } = hl.liq_map!;
    const { off } = liqMapBars(hl.liq_map!, TIGHT, RECT);
    const amount = (list: typeof bins): number => list.reduce((sum, bin) => sum + bin.long_usd_m + bin.short_usd_m, 0);
    const inside = bins.filter((bin) => bin.px < TIGHT.hi && bin.px + binUsd > TIGHT.lo);
    expect(off.above + off.below + amount(inside)).toBeCloseTo(amount(bins), 6);
    expect(off.above).toBeGreaterThan(0);
    expect(off.below).toBeGreaterThan(0);
  });

  it("空地图不产生横条", () => {
    expect(liqMapBars({ ...hl.liq_map!, bins: [] }, WIDE, RECT)).toEqual({ bars: [], off: { above: 0, below: 0 } });
  });
});

describe("清算估算带（模型）", () => {
  it("桶宽由相邻价位推出，推不出时用契约约定值", () => {
    expect(liqEstBinUsd(liq.profiles[0]!)).toBe(250);
    expect(inferBin([100], 250)).toBe(250);
    expect(inferBin([100, 300, 350], 250)).toBe(50);
  });

  it("多空强度各占一段", () => {
    const bars = liqEstBars(liq.profiles[1]!, WIDE, RECT);
    expectInside(bars);
    expect(new Set(bars.map((bar) => bar.side))).toEqual(new Set(["long", "short"]));
    expect(liqEstBars({ ...liq.profiles[1]!, bins: [] }, WIDE, RECT)).toEqual([]);
  });
});

describe("HL 成本带（实测）", () => {
  it("多头在中线右侧、空头在左侧", () => {
    const { bars, off } = costBandBars(hl.cost_bands!, WIDE, RECT);
    expectInside(bars);
    const mid = RECT.x + RECT.width / 2;
    for (const bar of bars) {
      if (bar.side === "long") expect(bar.x).toBe(mid);
      else expect(bar.x + bar.width).toBeCloseTo(mid, 6);
    }
    expect(off).toEqual({ above: 0, below: 0 });
    expect(costBandBars(hl.cost_bands!, TIGHT, RECT).off.above).toBeGreaterThan(0);
  });
});

describe("CEX 批次成本区（估算）", () => {
  it("已清场与已过期的不画；每所一列", () => {
    const item = cex.batches[0]!.items[0]!;
    const venue = {
      ...cex.batches[0]!,
      items: [
        { ...item, status: "cleared" as const },
        { ...item, status: "expired" as const },
        { ...item, status: "fresh" as const },
      ],
    };
    expect(liveBatches(venue)).toHaveLength(1);
    const zones = batchZones(cex, WIDE, RECT);
    expectInside(zones);
    const live = cex.batches.flatMap((row) => liveBatches(row));
    expect(zones.map((zone) => zone.id)).toEqual(live.map((row) => row.id));
    expect(zones.every((zone) => zone.height >= 3 && zone.midY !== null)).toBe(true);
  });

  it("中值在视野外时不给中线；整段在视野外不画", () => {
    const row = cex.batches[0]!.items.find((item) => item.status !== "cleared" && item.status !== "expired")!;
    const one = { batches: [{ ...cex.batches[0]!, items: [row] }] };
    const upper = { lo: (row.cost_mid + row.cost_hi) / 2, hi: row.cost_hi + 100 };
    expect(batchZones(one, upper, RECT)[0]).toMatchObject({ midY: null });
    expect(batchZones(one, { lo: 1, hi: 2 }, RECT)).toEqual([]);
  });
});

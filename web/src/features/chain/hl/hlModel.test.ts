import { describe, expect, it } from "vitest";

import type { CostBand, HlCoverage, LiqMap } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import {
  bandDominantSide,
  coverageBarPct,
  eventLiqText,
  magnetMissingReason,
  mapMissingReason,
  nearestBands,
  sourceSummary,
  topBins,
  wasSkipped,
} from "./hlModel.ts";

const hl = blockFixture("hl_positions").payload;
const coverage = (patch: Partial<HlCoverage>): HlCoverage => ({ ...hl.coverage, ...patch });
const map = hl.liq_map!;
const bands = hl.cost_bands!;

describe("覆盖率", () => {
  it("进度条封顶在 100，文字另给原值", () => {
    expect(coverageBarPct(79.08)).toBe(79.08);
    expect(coverageBarPct(103.2)).toBe(100);
    expect(coverageBarPct(null)).toBe(0);
  });

  it("地图为 null 时按覆盖状态说明原因", () => {
    expect(mapMissingReason(coverage({ state: "census", pct: 12 }))).toMatch(/地址普查中/);
    expect(mapMissingReason(coverage({ state: "census", pct: null }))).toMatch(/取不到全市场 OI/);
    // 状态已经够了却没有值：不许说成普查中
    expect(mapMissingReason(coverage({ state: "ok" }))).toMatch(/本轮没有算出/);
  });

  it("磁力为 null 时区分「覆盖不够」与「待清算额太少」，不当成均衡", () => {
    expect(magnetMissingReason(coverage({ state: "census" }))).toMatchObject({ short: "地址普查中" });
    expect(magnetMissingReason(coverage({ state: "warming" }))).toMatchObject({ short: "覆盖率不足" });
    expect(magnetMissingReason(coverage({ state: "ok" }))).toMatchObject({ short: "待清算额不足" });
    expect(magnetMissingReason(coverage({ state: "degraded" })).detail).toMatch(/过期/);
  });
});

describe("数据源", () => {
  it("全部正常只给个数；异常的带原因", () => {
    expect(sourceSummary(hl.data_health)).toEqual({ total: 7, okN: 7, failing: [] });
    const broken = hl.data_health.map((s, i) => (i === 0 ? { ...s, ok: false, error: null } : s));
    expect(sourceSummary(broken)).toEqual({
      total: 7,
      okN: 6,
      failing: ["hyperliquid.info（无错误信息）"],
    });
  });
});

describe("清算地图取数", () => {
  it("每侧按名义额取最大的几档，不改动原数组", () => {
    const before = map.bins.map((b) => b.px);
    expect(topBins(map.bins, "long", 2).map((b) => b.px)).toEqual([83_750, 79_250]);
    expect(topBins(map.bins, "short", 2).map((b) => b.px)).toEqual([115_500, 110_750]);
    expect(map.bins.map((b) => b.px)).toEqual(before);
  });

  it("没有该侧仓位时为空，不拿 0 额的档凑数", () => {
    const onlyShort: LiqMap = { ...map, bins: map.bins.filter((b) => b.short_usd_m > 0) };
    expect(topBins(onlyShort.bins, "long", 3)).toEqual([]);
  });
});

describe("成本带", () => {
  it("取离现价最近的几条，仍按价位降序", () => {
    const near = nearestBands(bands, 97_405, 3);
    expect(near.map((b) => b.lo)).toEqual([98_000, 97_000, 96_000]);
    expect(nearestBands(bands, 97_405, 99)).toHaveLength(bands.length);
  });

  it("没有现价时以现价所在带为中心；两者都没有就取最前面几条", () => {
    expect(nearestBands(bands, null, 1)[0]!.state_code).toBe("at_price");
    const noAnchor = bands.filter((b) => b.state_code !== "at_price");
    expect(nearestBands(noAnchor, null, 2)).toEqual(noAnchor.slice(0, 2));
  });

  it("占优方向：混合与现价带不判方向", () => {
    const of = (state_code: CostBand["state_code"]) => bandDominantSide({ ...bands[0]!, state_code });
    expect(of("long_trapped_above")).toBe("long");
    expect(of("short_profit_above")).toBe("short");
    expect(of("mixed")).toBeNull();
    expect(of("at_price")).toBeNull();
  });
});

describe("动向事件的强平价", () => {
  const event = hl.smart_events[1]!;
  it("有值 / 待确认 / 接口未给 / 已平仓 四种写法", () => {
    expect(eventLiqText(event)).toBe("106,820");
    expect(eventLiqText({ ...event, confirmed: false, liq_px: null })).toBe("待确认");
    expect(eventLiqText({ ...event, liq_px: null })).toBe("接口未给");
    expect(eventLiqText({ ...event, liq_px: null, pos_btc: 0 })).toBe("—");
  });

  it("已确认却连均价都没有：这一笔没单独查过，写「未查」，不推给接口", () => {
    const skipped = { ...event, liq_px: null, entry_px: null, leverage: null };
    expect(eventLiqText(skipped)).toBe("未查");
    expect(eventLiqText({ ...skipped, confirmed: false })).toBe("待确认");
    expect(eventLiqText({ ...skipped, pos_btc: 0 })).toBe("—");
    expect(wasSkipped(skipped)).toBe(true);
    expect(wasSkipped({ ...skipped, confirmed: false })).toBe(false);
    expect(wasSkipped({ ...skipped, pos_btc: 0 })).toBe(false);
    expect(wasSkipped({ ...skipped, entry_px: 98_000 })).toBe(false);
  });
});

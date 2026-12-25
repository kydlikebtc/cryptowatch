import { describe, expect, it } from "vitest";

import { fmtDateTime } from "../../../lib/format.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { ENTRY_BASIS, entryLines, entryText } from "./entry.ts";

const RECT = { x: 0, y: 100, width: 500, height: 400 };
const DOMAIN = { lo: 90, hi: 110 };
const side = (avgPx: number) => ({ avg_px: avgPx, add_btc: 12.5, trapped_usd_m: 3.2, n: 6 });
const stats = (long: number | null, short: number | null) => ({
  ref_px: 100,
  long: long === null ? null : side(long),
  short: short === null ? null : side(short),
  since_ms: null,
  min_addresses: null,
});

describe("加仓均价线", () => {
  it("按价位落在图上；单独一条时标签在线的上方", () => {
    expect(entryLines(stats(105, null), DOMAIN, RECT)).toEqual([
      { side: "long", y: 200, labelY: 196, text: "多头加仓均价 105 · 被套 $3.2M" },
    ]);
  });

  it.each([
    [105, 104.99],
    [104.99, 105],
    [105, 105],
  ])("两条挨着（%s / %s）时标签一上一下，不叠字", (long, short) => {
    const lines = entryLines(stats(long, short), DOMAIN, RECT);
    expect(lines).toHaveLength(2);
    const [high, low] = [...lines].sort((a, b) => a.labelY - b.labelY);
    expect(low!.labelY - high!.labelY).toBeGreaterThanOrEqual(13);
    expect(high!.y).toBeLessThanOrEqual(low!.y);
  });

  it("贴着上沿时标签放到下方，不出画布", () => {
    expect(entryLines(stats(109.9, null), DOMAIN, RECT)[0]!.labelY).toBeGreaterThan(RECT.y + 13);
  });

  it("户数不足的一侧不画；视野外（含刚好在边上）不画；没有统计时什么都不画", () => {
    expect(entryLines(stats(null, 95), DOMAIN, RECT).map((line) => line.side)).toEqual(["short"]);
    expect(entryLines(stats(110, 90), DOMAIN, RECT)).toEqual([]);
    expect(entryLines(stats(120, 80), DOMAIN, RECT)).toEqual([]);
    expect(entryLines(null, DOMAIN, RECT)).toEqual([]);
  });
});

describe("加仓均价的文字", () => {
  it("写明实测、只含被追踪地址、按窗口内加仓算", () => {
    for (const text of ["实测", "只含被追踪地址", "按窗口内加仓算"]) expect(ENTRY_BASIS).toContain(text);
  });

  it("写明断线与停机期间的加仓没计入，加仓量是下限", () => {
    expect(ENTRY_BASIS).toContain("断线与停机期间的加仓没有计入，加仓量是下限");
  });

  it("两侧读数来自数据块；一侧为空写户数不足，整体为空不假装有数", () => {
    const [, fourHours, , day] = blockFixture("panorama").payload.views;
    expect(entryText(day!)).toBe(
      "多头均价 97,412.4（7 户，加仓 342 BTC，被套 $13.1M）；空头均价 97,410.4（6 户，加仓 175 BTC，被套 $2.0M）；统计从时间窗起点算起",
    );
    expect(entryText(fourHours!)).toContain("空头不足 5 户，不给均价");
  });

  it("追踪开始得比视图晚：写明从何时起；旧快照不知道起点与下限，不编", () => {
    const week = blockFixture("panorama").payload.views.at(-1)!;
    const entry = week.hl_entry!;
    expect(entry.since_ms).toBeGreaterThan(week.start_ms);
    expect(entryText(week)).toContain(`统计从 ${fmtDateTime(entry.since_ms)} 起`);
    const old = entryText({ ...week, hl_entry: { ...entry, short: null, since_ms: null, min_addresses: null } });
    expect(old).toMatch(/空头户数不足，不给均价$/);
  });

  it.each([
    ["source_off", "HL 数据源已停用"],
    ["mark_stale", "取不到新鲜的 HL 标记价"],
    ["few_addresses", "两侧户数都不足"],
    [null, "没有带这项统计"],
  ] as const)("没有统计时写明原因：%s → %s", (gap, text) => {
    expect(entryText({ hl_entry: null, hl_entry_gap: gap, start_ms: 0 })).toContain(text);
  });
});

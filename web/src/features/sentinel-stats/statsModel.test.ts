import { describe, expect, it } from "vitest";

import type { StatsRow, WindowStats } from "../../contract/index.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { ageText, badgeView, baselineTable, defaultPeriod, fmtInterval, fmtShare, hasBaseline, statsFor, statsTable } from "./statsModel.ts";
import type { RuleStats, StatsKey } from "./statsModel.ts";

const block = blockFixture("sentinel_stats").payload;

const SPIKE: StatsKey = { rule_id: "price_spike", rule_version: "sentinel-rules-v2", dir: -1, severity: "warn" };
const BREAKOUT: StatsKey = { ...SPIKE, rule_id: "box_breakout", dir: 1 };
const PHASE: StatsKey = { ...SPIKE, rule_id: "wave_phase", dir: 0, severity: "info" };

function found(key: StatsKey): RuleStats {
  const stats = statsFor(block, key);
  if (stats === null) throw new Error("夹具里应该有这条规则的统计");
  return stats;
}

const EMPTY = { live: { "30d": null, all: null }, replay: { "30d": null, all: null } } as const;

function live30(row: StatsRow): RuleStats {
  return { ...EMPTY, live: { "30d": row, all: null } };
}

/** 改掉某一行 24 小时窗口的几个字段。 */
function patched(row: StatsRow, patch: Partial<WindowStats>, n = row.n): StatsRow {
  return { ...row, n, by_window: row.by_window.map((w) => (w.window_h === 24 ? { ...w, ...patch } : w)) };
}

describe("按聚合键取统计", () => {
  it("规则、版本、方向、严重度全都对上才算：不把反方向或别的严重度的数字贴过来", () => {
    expect(found(SPIKE).live["30d"]?.n).toBe(64);
    expect(statsFor(block, { ...SPIKE, dir: 1 })).toBeNull();
    expect(statsFor(block, { ...SPIKE, severity: "alert" })).toBeNull();
    expect(statsFor(block, { ...SPIKE, rule_version: "sentinel-rules-v0" })).toBeNull();
    expect(statsFor(block, { ...SPIKE, rule_id: "whale_open" })).toBeNull();
  });

  it("线上与回放、近 30 日与全部各归各位，没有的是 null", () => {
    const stats = found(BREAKOUT);
    expect(stats.live["30d"]?.n).toBe(12);
    expect(stats.live.all?.n).toBe(34);
    expect(stats.replay["30d"]).toBeNull();
    expect(stats.replay.all?.n).toBe(139);
  });
});

describe("徽标文案", () => {
  it("样本不足：只有样本数，不出现任何胜率", () => {
    expect(badgeView(found(BREAKOUT))).toEqual({ tag: "insufficient", text: "近 30 日 n=12 · 样本不足" });
  });

  it("低置信：24 小时顺向占比取整到 1%，带区间与「低置信」", () => {
    expect(badgeView(found(SPIKE))).toEqual({
      tag: "low_confidence",
      text: "近 30 日 n=64 · 24h 顺向 58%（区间 42–72）· 低置信",
    });
  });

  it("样本够多：有数值与区间，没有打标", () => {
    const row = patched(found(SPIKE).live["30d"]!, { sample_tag: "ok", filled: 120 }, 120);
    expect(badgeView(live30(row)).text).toBe("近 30 日 n=120 · 24h 顺向 58%（区间 42–72）");
  });

  it("无方向事件不谈胜率，只说平均涨跌幅", () => {
    const { text } = badgeView(found(PHASE));
    expect(text).toBe("近 30 日 n=47 · 24h 已回填 41 · 平均涨跌幅 1.86%（不分方向）· 低置信");
    expect(text).not.toContain("顺向");
  });

  it("有一部分还没回填：把百分比真正的分母写出来", () => {
    const row = patched(found(SPIKE).live["30d"]!, { filled: 61 });
    expect(badgeView(live30(row)).text).toContain("n=64 · 24h 已回填 61 · 顺向 58%");
  });

  it("触发够 30 次但到期的不够：说明不足的是已回填数", () => {
    const row = patched(found(BREAKOUT).live["30d"]!, { filled: 20 }, 40);
    expect(badgeView(live30(row)).text).toBe("近 30 日 n=40 · 24h 已回填 20 · 样本不足");
  });

  it("近 30 日没有线上触发：如实说明，不拿回放或更早的数字顶替", () => {
    const { live, replay } = found(BREAKOUT);
    const view = { tag: null, text: "近 30 日没有线上样本" };
    expect(badgeView({ live: { ...live, "30d": null }, replay })).toEqual(view);
    expect(badgeView({ ...EMPTY, replay })).toEqual(view);
  });

  it("没有 24 小时窗口时用最长的那个；一个窗口都没有时只报样本数", () => {
    const row = found(SPIKE).live["30d"]!;
    const short = { ...row, by_window: row.by_window.filter((w) => w.window_h < 24) };
    expect(badgeView(live30(short)).text).toContain("4h 顺向 52%");
    expect(badgeView(live30({ ...row, by_window: [] }))).toEqual({ tag: "insufficient", text: "近 30 日 n=64 · 样本不足" });
  });
});

describe("数字格式", () => {
  it("占比与区间取整到 1%；没有就是占位符，不是 0", () => {
    expect(fmtShare(57.8)).toBe("58%");
    expect(fmtShare(0)).toBe("0%");
    expect(fmtShare(null)).toBe("—");
    expect(fmtInterval(41.7, 72.4)).toBe("42–72");
    expect(fmtInterval(null, null)).toBe("—");
  });

  it("延迟与过期有文字说明，正常时没有", () => {
    expect([ageText("fresh"), ageText(null), ageText("delayed"), ageText("stale")]).toEqual([
      null, null, "数据延迟", "数据过期",
    ]);
  });
});

describe("默认周期", () => {
  it("近 30 日有任一来源的样本就先看近 30 日，否则看全部", () => {
    expect(defaultPeriod(found(SPIKE))).toBe("30d");
    const { live, replay } = found(BREAKOUT);
    expect(defaultPeriod({ live: { ...live, "30d": null }, replay })).toBe("all");
  });
});

describe("按窗口的表", () => {
  const labels = (row: StatsRow) => statsTable(row, block.windows_h, block.baseline).map((line) => line.label);
  const cells = (row: StatsRow, label: string) =>
    statsTable(row, block.windows_h, block.baseline).find((line) => line.label === label)?.cells ?? [];

  it("有方向：胜率带区间，收益带正负号，每个窗口一格", () => {
    const row = found(SPIKE).live["30d"]!;
    expect(cells(row, "已回填").map((c) => c.text)).toEqual(["64", "64", "64", "58"]);
    expect(cells(row, "顺向占比")[2]).toEqual({ text: "58%", sub: "42–72", tone: "flat" });
    expect(cells(row, "平均顺向收益")[2]).toEqual({ text: "+0.29%", tone: "up" });
    expect(cells(row, "相对同期基准")[2]).toEqual({ text: "+0.57%", tone: "up" });
    expect(cells(row, "平均最大不利")[2]).toEqual({ text: "−1.77%", tone: "down" });
    expect(cells(row, "样本分级").map((c) => c.text)).toEqual(["低置信", "低置信", "低置信", "低置信"]);
  });

  it.each([
    [0, "—"],
    [29, "—"],
    [30, "+0.57%"],
  ] as const)("同期基准只有 %i 个时点：相对同期基准写 %s，别的统计照给", (n, edge) => {
    const row = found(SPIKE).live["30d"]!;
    const baseline = block.baseline.map((item) => ({ ...item, n }));
    const lines = statsTable(row, block.windows_h, baseline);
    const cell = (label: string) => lines.find((line) => line.label === label)?.cells[2]?.text;
    expect(cell("相对同期基准")).toBe(edge);
    expect(cell("平均顺向收益")).toBe("+0.29%");
  });

  it("旧快照没有这个来源的基准行：服务端给了差值就照写", () => {
    const row = found(SPIKE).live["30d"]!;
    const live = block.baseline.filter((item) => item.source === "live");
    // 回放的基准只有 1 个时点，不能拿来判断线上这一行。
    const others = live.map((item) => ({ ...item, source: "replay" as const, n: 1 }));
    const edge = statsTable(row, block.windows_h, others).find((line) => line.label === "相对同期基准");
    expect(edge?.cells[2]?.text).toBe("+0.57%");
  });

  it("无方向：没有胜率、顺向收益、基准差这几行", () => {
    const shown = labels(found(PHASE).live["30d"]!);
    expect(shown).toContain("平均涨跌幅");
    expect(shown).toContain("平均最大上行");
    expect(shown.filter((label) => /顺向|基准|有利/.test(label))).toEqual([]);
  });

  it("样本不足的窗口：统计全是占位符，绝不显示 0；样本数照实写", () => {
    const row = found(BREAKOUT).live["30d"]!;
    for (const line of statsTable(row, block.windows_h, block.baseline)) {
      const texts = line.cells.map((cell) => cell.text);
      if (line.label === "已回填") expect(texts).toEqual(["12", "12", "11", "8"]);
      else if (line.label === "样本分级") expect(new Set(texts)).toEqual(new Set(["样本不足"]));
      else expect(new Set(texts)).toEqual(new Set(["—"]));
    }
  });

  it("块里缺某个窗口时那一格是占位符，不错位", () => {
    const row = found(SPIKE).live["30d"]!;
    const missing = { ...row, by_window: row.by_window.filter((w) => w.window_h !== 4) };
    expect(cells(missing, "顺向占比").map((c) => c.text)).toEqual(["47%", "—", "58%", "53%"]);
  });
});

describe("基准表", () => {
  it("按周期取，样本数为 0 时三个数字是占位符", () => {
    const lines = baselineTable(block, "30d", "live");
    expect(lines.map((line) => line.label)).toEqual(["时点数", "上涨占比", "平均收益", "平均涨跌幅"]);
    expect(lines[0]!.cells.map((c) => c.text)).toEqual(["180", "180", "174", "162"]);
    expect(lines[1]!.cells[2]!.text).toBe("54%");
    const blank = { up_share_pct: null, avg_ret_pct: null, avg_abs_ret_pct: null };
    const none = { source: "live", period: "30d", n: 0, ...blank } as const;
    const empty = { ...block, baseline: block.windows_h.map((window_h) => ({ ...none, window_h })) };
    expect(baselineTable(empty, "30d", "live").map((line) => line.cells[0]!.text)).toEqual(["0", "—", "—", "—"]);
  });

  it.each([
    [1, ["1", "—", "—", "—"]],
    [29, ["29", "—", "—", "—"]],
    [30, ["30", "100%", "+0.86%", "0.86%"]],
  ] as const)("时点数 %i：不满 30 个只给个数，不给百分比", (n, expected) => {
    const thin = { source: "live", period: "30d", n, up_share_pct: 100, avg_ret_pct: 0.86, avg_abs_ret_pct: 0.86 } as const;
    const few = { ...block, baseline: block.windows_h.map((window_h) => ({ ...thin, window_h })) };
    const [first] = few.windows_h.map((_, i) => baselineTable(few, "30d", "live").map((line) => line.cells[i]!));
    expect(first!.map((cell) => cell.text)).toEqual(expected);
    if (n < 30) expect(first![2]!.tone).not.toBe("up");
  });

  it("线上与回放各取各的，不混在一起", () => {
    const counts = (source: "live" | "replay") => baselineTable(block, "all", source)[0]!.cells.map((c) => c.text);
    expect(counts("live")).toEqual(["378", "378", "372", "360"]);
    expect(counts("replay")).toEqual(["4,386", "4,386", "4,380", "4,368"]);
  });

  it("没有回放样本的周期就没有回放基准，不拿线上的顶替", () => {
    expect(hasBaseline(block, "all", "replay")).toBe(true);
    expect(hasBaseline(block, "30d", "replay")).toBe(false);
    expect(baselineTable(block, "30d", "replay")[0]!.cells.map((c) => c.text)).toEqual(["—", "—", "—", "—"]);
  });
});

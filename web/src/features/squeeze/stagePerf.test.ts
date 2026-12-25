import { describe, expect, it } from "vitest";

import { parseEnvelope } from "../../contract/index.ts";
import type { SqueezeBlock } from "../../contract/index.ts";
import { rawLegacyFixture, squeezeFixture } from "../../test/fixtures.ts";
import { hasPerf, hasSignalRecords, perfCell, perfPeriods, perfRows, perfWindows } from "./stagePerf.ts";

const block = squeezeFixture().payload;
const legacy = parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.0")).payload;

const cellsOf = (source: SqueezeBlock, stage: string, period: number) =>
  perfRows(source, period).find((row) => row.stage.code === stage)!.perf!.by_window.map(perfCell);

describe("阶段事后表现：能不能用、有哪些周期与窗口", () => {
  it("现行快照给出周期与窗口，旧快照没有", () => {
    expect(hasPerf(block)).toBe(true);
    expect(perfPeriods(block)).toEqual([7, 90]);
    expect(perfWindows(block)).toEqual([4, 24, 48, 72]);
    expect(hasPerf(legacy)).toBe(false);
  });

  it("新规则刚上线、还没有任何信号：仍按新口径显示，而不是退回旧表", () => {
    const fresh = { ...block, signals: [], stage_perf: [] };
    expect(hasPerf(fresh)).toBe(true);
    expect(perfPeriods(fresh)).toEqual([7, 90]);
    expect(perfRows(fresh, 7).every((row) => row.perf === null)).toBe(true);
  });

  it("规则没写周期、但数据里有：按数据里的来，不丢行", () => {
    const signals = { ...block.rules.signals, perf_periods_d: [] };
    expect(perfPeriods({ ...block, rules: { ...block.rules, signals } })).toEqual([7, 90]);
  });
});

describe("阶段事后表现：行与格", () => {
  it("每个会记信号的阶段一行，顺序同规则；观察阶段不记信号，不列", () => {
    expect(perfRows(block, 90).map((row) => row.stage.code)).toEqual(["PUMPING", "IGNITE", "STEALTH", "WASHOUT"]);
    expect(perfRows(block, 90).map((row) => row.perf?.n)).toEqual([23, 96, 164, 34]);
  });

  it("这个周期里没有信号的阶段留一行空的，不写 0", () => {
    const only = block.stage_perf.filter((row) => row.stage_code !== "IGNITE");
    const row = perfRows({ ...block, stage_perf: only }, 7).find((item) => item.stage.code === "IGNITE");
    expect(row?.perf).toBeNull();
  });

  it("同一阶段出现两个规则版本时各占一行，不合并也不丢", () => {
    const old = { ...block.stage_perf.find((row) => row.stage_code === "PUMPING" && row.period_d === 7)!, rule_version: "v0.0" };
    const rows = perfRows({ ...block, stage_perf: [...block.stage_perf, old] }, 7);
    expect(rows.filter((row) => row.stage.code === "PUMPING").map((row) => row.perf?.rule_version)).toEqual(["v0.3", "v0.0"]);
  });

  it("样本不足：只有次数，没有任何统计值", () => {
    expect(cellsOf(block, "PUMPING", 90)[0]).toEqual({ kind: "insufficient", filled: 23 });
    expect(cellsOf(block, "WASHOUT", 90).at(-1)).toEqual({ kind: "insufficient", filled: 28 });
  });

  it("样本够的：胜率取整并带区间，另有次数与分级", () => {
    expect(cellsOf(block, "STEALTH", 90)[1]).toEqual({
      kind: "stats",
      avgRet: 1.39,
      medRet: 0.83,
      winText: "57%（49–65）",
      mfe: 10.78,
      mae: -9.31,
      countText: "161 次",
      title: "已回填 161 次，其中互不重叠 132 次",
    });
    expect(cellsOf(block, "IGNITE", 90)[0]).toMatchObject({ winText: "52%（42–62）", countText: "96 次 · 低置信" });
  });
});

describe("hasSignalRecords：什么都没有时才说「暂无信号记录」", () => {
  it("有信号、有表现、旧统计有次数，任一即算有", () => {
    const none = { ...block, signals: [], stage_perf: [], stage_stats: [] };
    expect(hasSignalRecords(none)).toBe(false);
    expect(hasSignalRecords({ ...none, stage_stats: block.stage_stats.map((row) => ({ ...row, count: 0 })) })).toBe(false);
    expect(hasSignalRecords({ ...none, signals: block.signals })).toBe(true);
    expect(hasSignalRecords({ ...none, stage_perf: block.stage_perf })).toBe(true);
    expect(hasSignalRecords({ ...none, stage_stats: block.stage_stats })).toBe(true);
  });
});

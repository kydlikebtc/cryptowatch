import { describe, expect, it } from "vitest";

import type { SqueezeCandidate } from "../../contract/index.ts";
import { parseEnvelope } from "../../contract/index.ts";
import { rawLegacyFixture, squeezeFixture } from "../../test/fixtures.ts";
import { DEFAULT_FILTER, filterCandidates, isFilterActive, knowsHits, withoutHit } from "./filters.ts";
import { computeKpis } from "./kpis.ts";
import { topOiSurge, topPowderKegs } from "./rankings.ts";
import { DEFAULT_SORT, nextSort, sortCandidates } from "./sorting.ts";

const block = squeezeFixture().payload;
const all = block.candidates;
const ids = (rows: readonly SqueezeCandidate[]) => rows.map((c) => `${c.exchange}:${c.sym}`);

describe("computeKpis", () => {
  const kpis = computeKpis(block, { gradeS: "STEALTH", gradeA: "IGNITE" });

  it("扫描覆盖与深扫数量", () => {
    expect(kpis.universe).toEqual({ binance: 542, okx: 268, total: 810 });
    expect(kpis.deepScanned).toEqual({ binance: 150, okx: 121, total: 271 });
    expect(kpis.listed).toBe(16);
  });

  it("双所重合与强共振", () => {
    expect(kpis.dualCount).toBe(5);
    expect(kpis.strongDualCount).toBe(2);
  });

  it("各等级与状态计数", () => {
    expect(kpis.sCount).toBe(3);
    expect(kpis.aCount).toBe(3);
    expect(kpis.pumpingCount).toBe(3);
    expect(kpis.negFundingCount).toBe(13);
  });

  it("头号标的是最高分（同分取成交额大的）", () => {
    expect(kpis.top?.sym).toBe("ZEPH");
    expect(kpis.top?.exchange).toBe("binance");
  });

  it("没有候选时头号标的为空", () => {
    const empty = computeKpis({ ...block, candidates: [], dual: [] }, { gradeS: "STEALTH", gradeA: "IGNITE" });
    expect(empty.top).toBeNull();
    expect(empty.dualCount).toBe(0);
    expect(empty.sCount).toBe(0);
  });
});

describe("filterCandidates", () => {
  it("默认筛选不过滤任何行", () => {
    expect(filterCandidates(all, DEFAULT_FILTER)).toHaveLength(16);
    expect(isFilterActive(DEFAULT_FILTER)).toBe(false);
  });

  it("按交易所", () => {
    const rows = filterCandidates(all, { ...DEFAULT_FILTER, exchange: "okx" });
    expect(rows).toHaveLength(8);
    expect(rows.every((c) => c.exchange === "okx")).toBe(true);
  });

  it("按阶段（可多选）", () => {
    expect(filterCandidates(all, { ...DEFAULT_FILTER, stages: ["STEALTH"] })).toHaveLength(3);
    expect(filterCandidates(all, { ...DEFAULT_FILTER, stages: ["STEALTH", "IGNITE"] })).toHaveLength(6);
  });

  it("仅无现货", () => {
    const rows = filterCandidates(all, { ...DEFAULT_FILTER, noSpotOnly: true });
    expect(rows).toHaveLength(7);
    expect(rows.every((c) => !c.has_spot)).toBe(true);
  });

  it("最低分", () => {
    expect(filterCandidates(all, { ...DEFAULT_FILTER, minScore: 76 })).toHaveLength(7);
  });

  it("按代码搜索，不区分大小写", () => {
    expect(ids(filterCandidates(all, { ...DEFAULT_FILTER, query: " ze " }))).toEqual([
      "binance:ZEPH",
      "okx:ZEPH",
    ]);
  });

  it("按命中条件：只留命中这一项的标的", () => {
    const filter = { ...DEFAULT_FILTER, hit: "f4.basis" };
    const rows = filterCandidates(all, filter);
    expect(ids(rows)).toEqual(["binance:ZEPH", "okx:ZEPH", "binance:LUMO", "okx:LUMO", "binance:EMBER"]);
    expect(isFilterActive(filter)).toBe(true);
    expect(filterCandidates(all, { ...filter, exchange: "okx" })).toHaveLength(2);
  });

  it("旧快照没有结构化的命中条件：能认出来，并只去掉这一项筛选", () => {
    const legacy = parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.0")).payload.candidates;
    expect(knowsHits(all)).toBe(true);
    expect(knowsHits([])).toBe(true);
    expect(knowsHits(legacy)).toBe(false);
    // 总分为 0 的标的本来就没有命中项，不能据此当成旧快照。
    expect(knowsHits([{ ...all[0]!, squeeze_score: 0, trigger_hits: [] }])).toBe(true);
    const filter = { ...DEFAULT_FILTER, exchange: "okx", hit: "f4.basis" } as const;
    expect(withoutHit(filter)).toEqual({ ...DEFAULT_FILTER, exchange: "okx" });
    expect(filterCandidates(legacy, withoutHit(filter))).toHaveLength(8);
  });

  it("条件叠加，并能识别筛选是否生效", () => {
    const filter = { ...DEFAULT_FILTER, exchange: "binance", noSpotOnly: true, minScore: 90 } as const;
    expect(ids(filterCandidates(all, filter))).toEqual(["binance:ZEPH"]);
    expect(isFilterActive(filter)).toBe(true);
  });

  it("不修改入参", () => {
    const snapshot = [...all];
    filterCandidates(all, { ...DEFAULT_FILTER, minScore: 50 });
    expect(all).toEqual(snapshot);
  });
});

describe("sortCandidates", () => {
  it("默认按总分降序", () => {
    const rows = sortCandidates(all, DEFAULT_SORT);
    const scores = rows.map((c) => c.squeeze_score);
    expect(scores).toEqual([...scores].sort((a, b) => b - a));
  });

  it("按费率升序，最负的排最前", () => {
    const rows = sortCandidates(all, { key: "funding_pct", dir: "asc" });
    expect(rows[0]!.sym).toBe("EMBER");
  });

  it("空值无论升降序都排最后", () => {
    const asc = sortCandidates(all, { key: "doi_48h_pct", dir: "asc" });
    const desc = sortCandidates(all, { key: "doi_48h_pct", dir: "desc" });
    expect(asc.at(-1)!.sym).toBe("QUILL");
    expect(desc.at(-1)!.sym).toBe("QUILL");
    expect(desc[0]!.doi_48h_pct).toBe(142);
    expect(asc[0]!.doi_48h_pct).toBe(-20.1);
  });

  it("按代码排序用字符串比较", () => {
    const rows = sortCandidates(all, { key: "sym", dir: "asc" });
    expect(rows[0]!.sym).toBe("EMBER");
    expect(rows.at(-1)!.sym).toBe("ZEPH");
  });

  it("按阶段排序遵循判定优先级", () => {
    const rows = sortCandidates(all, { key: "stage_code", dir: "asc" });
    expect(rows[0]!.stage_code).toBe("PUMPING");
    expect(rows.at(-1)!.stage_code).toBe("WATCH");
  });

  it("排序稳定且不修改入参", () => {
    const snapshot = [...all];
    const rows = sortCandidates(all, { key: "squeeze_score", dir: "desc" });
    expect(all).toEqual(snapshot);
    expect(rows).not.toBe(all);
    expect(ids(rows).slice(0, 2)).toEqual(["binance:ZEPH", "okx:ZEPH"]);
  });

  it("nextSort：同列翻转方向，换列用该列的默认方向", () => {
    expect(nextSort({ key: "squeeze_score", dir: "desc" }, "squeeze_score")).toEqual({
      key: "squeeze_score",
      dir: "asc",
    });
    expect(nextSort({ key: "squeeze_score", dir: "asc" }, "funding_pct")).toEqual({
      key: "funding_pct",
      dir: "asc",
    });
    expect(nextSort({ key: "squeeze_score", dir: "asc" }, "vol_24h_m")).toEqual({
      key: "vol_24h_m",
      dir: "desc",
    });
    expect(nextSort({ key: "squeeze_score", dir: "asc" }, "sym")).toEqual({ key: "sym", dir: "asc" });
  });
});

describe("排行榜", () => {
  it("48h OI 暴增：只取正增长，按增幅降序，截取前 N", () => {
    const rows = topOiSurge(all, 18);
    expect(rows).toHaveLength(12);
    expect(rows[0]!.doi_48h_pct).toBe(142);
    expect(rows.every((c) => (c.doi_48h_pct ?? 0) > 0)).toBe(true);
    expect(topOiSurge(all, 3)).toHaveLength(3);
  });

  it("逼空火药桶：负费率且达到入榜分，按总分降序、费率更负者优先", () => {
    const rows = topPowderKegs(all, { limit: 20, minScore: block.rules.list_min_score });
    expect(rows).toHaveLength(11);
    expect(ids(rows).slice(0, 2)).toEqual(["binance:ZEPH", "okx:ZEPH"]);
    expect(rows.every((c) => (c.funding_pct ?? 0) < 0 && c.squeeze_score >= 40)).toBe(true);
    expect(topPowderKegs(all, { limit: 4, minScore: 40 })).toHaveLength(4);
  });
});

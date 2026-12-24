import { describe, expect, it } from "vitest";

import { blockFixture, jsonSchema, rawFixture, rawLegacyFixture } from "../test/fixtures.ts";
import {
  BLOCK_NAMES,
  ENVELOPE_SCHEMAS,
  HIT_CODES,
  MAX_IMPORTANT_EVENTS,
  P5_BLOCK_NAMES,
  SEVERITIES,
  TERMINAL_BLOCK_NAMES,
  parseEnvelope,
} from "./index.ts";
import type { BlockName, Severity } from "./index.ts";

type Json = Record<string, unknown>;

/** 改一处 payload 再校验；返回是否仍被接受。 */
function acceptsAfter(block: BlockName, mutate: (payload: Json) => void): boolean {
  const envelope = structuredClone(rawFixture(block)) as Json & { payload: Json };
  mutate(envelope.payload);
  return ENVELOPE_SCHEMAS[block].safeParse(envelope).success;
}

const rows = (value: unknown): Json[] => value as Json[];
const isImportant = (severity: Severity): boolean => SEVERITIES.indexOf(severity) >= SEVERITIES.indexOf("warn");

describe("P5 · 旧版快照仍能打开，新键取「不知道」", () => {
  it("sentinels / chain_sentinels 1.0：重要事件总数是 null 而不是 0", () => {
    for (const block of ["sentinels", "chain_sentinels"] as const) {
      const { payload, schema_version } = parseEnvelope(block, rawLegacyFixture(`${block}-1.0`));
      expect(schema_version).toBe(`${block}-1.0`);
      expect(payload.events.some((event) => isImportant(event.severity)), block).toBe(true);
      expect(payload.important).toEqual([]);
      expect(payload.important_n_24h).toBeNull();
    }
  });

  it("ladder-1.1 / chain_ladder-1.0：没有规则版本，条目照常", () => {
    const ladder = parseEnvelope("ladder", rawLegacyFixture("ladder-1.1")).payload;
    const chain = parseEnvelope("chain_ladder", rawLegacyFixture("chain_ladder-1.0")).payload;
    for (const payload of [ladder, chain]) {
      expect(payload.rule_version).toBeNull();
      expect(payload.past.length).toBeGreaterThan(0);
    }
  });

  it("derivatives-1.0：没有净流窗口，合计行不点名缺谁", () => {
    const { payload } = parseEnvelope("derivatives", rawLegacyFixture("derivatives-1.0"));
    expect(payload.flow_windows).toEqual([]);
    expect(payload.oi.map((row) => row.missing_venues)).toEqual(payload.oi.map(() => []));
  });

  it("squeeze-1.0：没有结构化触发项、进入时刻与分窗口表现；信号口径按旧行为读", () => {
    const { payload } = parseEnvelope("squeeze", rawLegacyFixture("squeeze-1.0"));
    expect(payload.candidates.every((row) => row.triggers.length > 0)).toBe(true);
    for (const row of payload.candidates) expect(row).toMatchObject({ trigger_hits: [], stage_entered_ms: null });
    for (const row of payload.signals) expect(row).toMatchObject({ prev_stage_code: null, given_up_h: [] });
    expect(payload.stage_perf).toEqual([]);
    expect(payload.rules.signals).toMatchObject({ repeat_in_stage: true, stage_gap_min: 0, perf_periods_d: [] });
  });
});

describe("P5 · 现行夹具", () => {
  it("版本号都已升级，内容不丢失", () => {
    const versions = {
      sentinels: "1.1",
      chain_sentinels: "1.1",
      ladder: "1.2",
      chain_ladder: "1.1",
      derivatives: "1.1",
      squeeze: "1.1",
      chain_sentinel_stats: "1.0",
    } as const;
    for (const [block, version] of Object.entries(versions) as [keyof typeof versions, string][]) {
      const raw = rawFixture(block);
      const parsed = parseEnvelope(block, raw);
      expect(parsed.schema_version).toBe(`${block}-${version}`);
      expect(parsed).toEqual(raw);
    }
  });

  it("chain_sentinel_stats 在终端页的拉取范围里，结构与 sentinel_stats 相同", () => {
    expect(P5_BLOCK_NAMES).toEqual(["chain_sentinel_stats"]);
    expect(TERMINAL_BLOCK_NAMES).toEqual(expect.arrayContaining([...P5_BLOCK_NAMES]));
    expect(new Set(BLOCK_NAMES).size).toBe(BLOCK_NAMES.length);
    const { payload } = blockFixture("chain_sentinel_stats");
    expect(payload.rows.length).toBeGreaterThan(0);
    expect(payload.rows.every((row) => row.source === "live")).toBe(true);
  });

  it("链上哨兵：低严重度事件刷屏时，被挤出「最近 40 条」的重要事件仍在 important 里", () => {
    const { events, important, important_n_24h } = blockFixture("chain_sentinels").payload;
    const listed = new Set(events.map((event) => event.id));
    expect(important.filter((event) => !listed.has(event.id))).toHaveLength(1);
    expect(important.every((event) => isImportant(event.severity))).toBe(true);
    expect(important_n_24h).toBe(important.length);
  });

  it("合计 OI 点名缺哪一所；三个净流窗口齐全", () => {
    const { oi, flow_windows } = blockFixture("derivatives").payload;
    expect(oi[0]).toMatchObject({ venue: "total", missing_venues: ["binance_coinm"] });
    expect(oi.find((row) => row.venue === "binance_coinm")?.oi_btc).toBeNull();
    expect(flow_windows.map((row) => row.hours)).toEqual([1, 4, 24]);
  });

  it("妖币雷达：触发项、阶段来由、已放弃的窗口、两种样本量的阶段表现", () => {
    const { candidates, signals, stage_perf } = blockFixture("squeeze").payload;
    expect(new Set(candidates.flatMap((row) => row.trigger_hits.map((hit) => hit.code)))).toEqual(new Set(HIT_CODES));
    expect(candidates.some((row) => row.stage_entered_ms !== null)).toBe(true);
    const abandoned = signals.filter((row) => row.given_up_h.length > 0);
    expect(abandoned.map((row) => [row.given_up_h, row.outcomes["72h"]])).toEqual([[[72], null]]);
    const tags = new Set(stage_perf.flatMap((row) => row.by_window.map((cell) => cell.sample_tag)));
    expect(tags).toEqual(new Set(["insufficient", "low_confidence", "ok"]));
  });
});

describe("P5 · 严格性", () => {
  it("不认识的触发代码不影响整块解析（新规则先于页面上线时）", () => {
    const envelope = structuredClone(rawFixture("squeeze")) as { payload: { candidates: Json[] } };
    const hits = rows(envelope.payload.candidates[0]?.["trigger_hits"]);
    hits.push({ code: "f7.brand_new", score: 5, value: null });
    const parsed = parseEnvelope("squeeze", envelope).payload.candidates[0];
    expect(parsed?.trigger_hits.at(-1)?.code).toBe("f7.brand_new");
  });

  it("页面列的触发代码与契约的枚举一致", () => {
    const { $defs } = jsonSchema("squeeze") as { $defs: Record<string, { properties: Record<string, Json> }> };
    expect($defs["TriggerHit"]?.properties["code"]?.["enum"]).toEqual([...HIT_CODES]);
  });

  it("新键给了就要合法", () => {
    const first = (value: unknown): Json => rows(value)[0] as Json;
    const bad: readonly (readonly [BlockName, (p: Json) => void])[] = [
      ["sentinels", (p) => (p["important_n_24h"] = -1)],
      ["sentinels", (p) => (first(p["important"])["severity"] = "fatal")],
      ["sentinels", (p) => (p["important"] = Array.from({ length: MAX_IMPORTANT_EVENTS + 1 }, () => first(p["important"])))],
      ["ladder", (p) => (p["rule_version"] = "")],
      ["derivatives", (p) => (first(p["oi"])["missing_venues"] = ["kraken"])],
      ["derivatives", (p) => (first(p["flow_windows"])["spot_vol_btc"] = -1)],
      ["derivatives", (p) => delete first(p["flow_windows"])["end_ms"]],
      ["squeeze", (p) => (first(first(p["candidates"])["trigger_hits"])["score"] = 0)],
      ["squeeze", (p) => (first(p["candidates"])["stage_entered_ms"] = "昨天")],
      ["squeeze", (p) => (first(p["signals"])["prev_stage_code"] = "MOON")],
      ["squeeze", (p) => (first(p["stage_perf"])["n"] = 0)],
      ["squeeze", (p) => (first(p["stage_perf"])["by_window"] = [])],
      ["chain_sentinel_stats", (p) => (first(p["rows"])["period"] = "7d")],
    ];
    for (const [i, [block, mutate]] of bad.entries()) {
      expect(acceptsAfter(block, mutate), `第 ${i} 个（${block}）`).toBe(false);
    }
  });

  it("算不出的净流一侧整侧为 null，照常解析", () => {
    const blank = (p: Json): void => {
      Object.assign(rows(p["flow_windows"])[2] as Json, { spot_net_btc: null, spot_vol_btc: null });
    };
    expect(acceptsAfter("derivatives", blank)).toBe(true);
  });
});

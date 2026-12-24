import { describe, expect, it } from "vitest";

import { p4Fixture, rawFixture, rawLegacyFixture, rawP4Fixture } from "../test/fixtures.ts";
import {
  BLOCK_NAMES,
  ENVELOPE_SCHEMAS,
  MAX_SCORE_HISTORY,
  P4_BLOCK_NAMES,
  SUSPECT_MODEL_IDS,
  SchemaVersionError,
  TERMINAL_BLOCK_NAMES,
  parseEnvelope,
} from "./index.ts";

type Json = Record<string, unknown>;
type P4Block = (typeof P4_BLOCK_NAMES)[number] | "pivots" | "macro";

function clone<T>(value: T): T {
  return structuredClone(value);
}

function raw(block: P4Block): Json & { payload: Json } {
  const source = block === "pivots" || block === "macro" ? rawP4Fixture(block) : rawFixture(block);
  return clone(source) as Json & { payload: Json };
}

/** 改一处再校验；返回是否仍被接受。 */
function acceptsAfter(block: P4Block, mutate: (payload: Json) => void): boolean {
  const envelope = raw(block);
  mutate(envelope.payload);
  return ENVELOPE_SCHEMAS[block].safeParse(envelope).success;
}

describe("P4 新块 · 夹具内容", () => {
  it.each(P4_BLOCK_NAMES)("%s 夹具通过 zod 校验且内容不丢失", (block) => {
    expect(parseEnvelope(block, rawFixture(block))).toEqual(rawFixture(block));
  });

  it("两个新块都在终端页的拉取范围里；块清单没有重复", () => {
    expect(TERMINAL_BLOCK_NAMES).toEqual(expect.arrayContaining([...P4_BLOCK_NAMES]));
    expect(BLOCK_NAMES).toEqual(expect.arrayContaining([...TERMINAL_BLOCK_NAMES]));
    expect(new Set(BLOCK_NAMES).size).toBe(BLOCK_NAMES.length);
  });

  it("score：线上版是未经回测的先验等权版，影子版带训练区间", () => {
    const { payload } = parseEnvelope("score", rawFixture("score"));
    expect(payload.live).toMatchObject({ status: "experimental", trained: null });
    expect(payload.shadow).toMatchObject({ status: "calibrated" });
    expect(payload.disclosure.ic).toBeNull();
    expect(payload.disclosure.notes.length).toBeGreaterThan(0);
    expect(payload.history).toHaveLength(MAX_SCORE_HISTORY);
    expect(payload.factors).toHaveLength(53);
    const missing = payload.factors.filter((f) => f.reason !== null);
    expect(missing.length).toBeGreaterThan(0);
    expect(missing.every((f) => f.norm === null && f.cat === null && f.points === null)).toBe(true);
  });

  it("sentinel_stats：样本不足的窗口除样本数外全是 null", () => {
    const { payload } = parseEnvelope("sentinel_stats", rawFixture("sentinel_stats"));
    const windows = payload.rows.flatMap((row) => row.by_window);
    const short = windows.filter((w) => w.sample_tag === "insufficient");
    expect(short.length).toBeGreaterThan(0);
    for (const { window_h, filled, sample_tag, ...stats } of short) {
      expect([window_h > 0, filled < 30, sample_tag]).toEqual([true, true, "insufficient"]);
      expect(Object.values(stats).every((v) => v === null)).toBe(true);
    }
  });
});

describe("P4 新块 · 严格性", () => {
  const live = (p: Json): Json => p["live"] as Json;
  const factor = (p: Json): Json => (p["factors"] as Json[])[0] as Json;
  const row = (p: Json): Json => (p["rows"] as Json[])[0] as Json;
  const win = (p: Json): Json => (row(p)["by_window"] as Json[])[0] as Json;

  it("score：分数、分档、权重、原因都受约束；分数可以整体为 null", () => {
    const bad: readonly ((p: Json) => void)[] = [
      (p) => (live(p)["score"] = 101),
      (p) => (live(p)["score"] = 12.5),
      (p) => (live(p)["band"] = "moon"),
      (p) => (live(p)["config_hash"] = "abc"),
      (p) => delete live(p)["trained"],
      (p) => (factor(p)["norm"] = 1.2),
      (p) => (factor(p)["reason"] = "unknown"),
      (p) => (factor(p)["sign"] = 2),
      (p) => ((p["disclosure"] as Json)["notes"] = []),
      (p) => delete p["shadow"],
    ];
    for (const [i, mutate] of bad.entries()) expect(acceptsAfter("score", mutate), `第 ${i} 个`).toBe(false);
    const insufficient = (p: Json): void => {
      Object.assign(live(p), { score: null, band: null, band_label: "数据不足" });
      Object.assign(p, { shadow: null, preview: null, history: [], range_30d: null, shadow_track: null });
    };
    expect(acceptsAfter("score", insufficient)).toBe(true);
  });

  it("sentinel_stats：分级、来源、周期、百分数范围受约束；没有行也合法", () => {
    const bad: readonly ((p: Json) => void)[] = [
      (p) => (win(p)["sample_tag"] = "great"),
      (p) => (win(p)["win_rate_pct"] = 120),
      (p) => delete win(p)["edge_pct"],
      (p) => (row(p)["source"] = "paper"),
      (p) => (row(p)["period"] = "7d"),
      (p) => (row(p)["n"] = 0),
      (p) => (p["windows_h"] = []),
    ];
    for (const [i, mutate] of bad.entries()) {
      expect(acceptsAfter("sentinel_stats", mutate), `第 ${i} 个`).toBe(false);
    }
    expect(acceptsAfter("sentinel_stats", (p) => Object.assign(p, { rows: [], baseline: [] }))).toBe(true);
  });

  it("新块同样先做版本检查", () => {
    for (const block of P4_BLOCK_NAMES) {
      const next = { ...raw(block), schema_version: `${block}-2.0` };
      expect(() => parseEnvelope(block, next), block).toThrow(SchemaVersionError);
    }
  });
});

describe("pivots-1.1 / macro-1.1", () => {
  it("可用态夹具通过校验且内容不丢失", () => {
    expect(p4Fixture("pivots")).toEqual(rawP4Fixture("pivots"));
    expect(p4Fixture("macro")).toEqual(rawP4Fixture("macro"));
    const { suspected } = p4Fixture("pivots").payload;
    expect(suspected.models.map((m) => m.id)).toEqual([...SUSPECT_MODEL_IDS]);
    expect(suspected.models.filter((m) => m.fired)).toHaveLength(suspected.fired_high + suspected.fired_low);
    const { items, events } = p4Fixture("macro").payload;
    expect(items.filter((i) => i.stale).map((i) => i.id)).toEqual(["onchain_cdd"]);
    expect(events.map((e) => e.kind)).toEqual(["pce", "nfp", "fomc"]);
  });

  it("1.0 的 payload 仍能解析：缺的键取默认值", () => {
    const pivots = parseEnvelope("pivots", rawLegacyFixture("pivots-1.0"));
    expect(pivots.schema_version).toBe("pivots-1.0");
    expect(pivots.payload.suspected).toEqual({
      available: false,
      reason: "第 5 期",
      as_of_ms: null,
      rule_version: null,
      base_rate_all_pct: null,
      base_rate_rows_pct: null,
      fired_high: 0,
      fired_low: 0,
      models: [],
      combos: null,
    });
    const macro = parseEnvelope("macro", rawLegacyFixture("macro-1.0")).payload;
    expect(macro.events).toEqual([]);
    expect(macro.items).toHaveLength(7);
    for (const item of macro.items) {
      expect(item).toMatchObject({ kv: [], note: null, attribution: null, stale: false });
    }
  });

  it("新键给了就要合法", () => {
    const suspected = (p: Json): Json => p["suspected"] as Json;
    const model = (p: Json): Json => (suspected(p)["models"] as Json[])[0] as Json;
    const event = (p: Json): Json => (p["events"] as Json[])[0] as Json;
    expect(acceptsAfter("pivots", (p) => (model(p)["kind"] = "flat"))).toBe(false);
    expect(acceptsAfter("pivots", (p) => (model(p)["score"] = 140))).toBe(false);
    expect(acceptsAfter("pivots", (p) => delete model(p)["n"])).toBe(false);
    expect(acceptsAfter("pivots", (p) => (suspected(p)["fired_high"] = -1))).toBe(false);
    expect(acceptsAfter("macro", (p) => (event(p)["kind"] = "other"))).toBe(false);
    expect(acceptsAfter("macro", (p) => (event(p)["importance"] = "low"))).toBe(false);
    expect(acceptsAfter("macro", (p) => (((p["items"] as Json[])[0] as Json)["kv"] = [["只有键"]]))).toBe(false);
  });
});

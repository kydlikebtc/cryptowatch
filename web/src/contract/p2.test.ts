import { describe, expect, it } from "vitest";

import { rawFixture, rawLegacyFixture } from "../test/fixtures.ts";
import {
  BOOSTER_IDS,
  DEFAULT_VIEW_PCT,
  ENVELOPE_SCHEMAS,
  MAX_BLOCK_EVENTS,
  PHASE_CODES,
  PIVOT_LEVELS,
  SENTINEL_CATS,
  SchemaVersionError,
  TERMINAL_BLOCK_NAMES,
  parseEnvelope,
} from "./index.ts";

type Json = Record<string, unknown>;

function clone<T>(value: T): T {
  return structuredClone(value);
}

/** 取一份可随意改动的原始 payload。 */
function payloadOf(block: "range" | "pivots" | "sentinels" | "ladder"): Json {
  return (clone(rawFixture(block)) as { payload: Json }).payload;
}

function accepts(block: "range" | "pivots" | "sentinels" | "ladder", payload: Json): boolean {
  const raw = { ...(clone(rawFixture(block)) as Json), payload };
  return ENVELOPE_SCHEMAS[block].safeParse(raw).success;
}

describe("P2 新块 · 夹具内容", () => {
  it("终端页的块清单包含三个新块", () => {
    expect(TERMINAL_BLOCK_NAMES).toEqual(expect.arrayContaining(["range", "pivots", "sentinels"]));
  });

  it("range：4H 在箱体内、1H 在破位后流程；波段 6 阶段与 6 个助推因子", () => {
    const { payload } = parseEnvelope("range", rawFixture("range"));
    expect(payload.range_4h.in_range).toBe(true);
    expect(payload.range_4h.breakout).toBeNull();
    expect(payload.range_1h.in_range).toBe(false);
    expect(payload.range_1h.breakout?.dir).toBe(1);
    expect(payload.wave.wave.phase_code).toBe("mature");
    expect(payload.wave.boosters.map((b) => b.id)).toEqual([...BOOSTER_IDS]);
    expect(payload.wave.boosters.filter((b) => !b.available).map((b) => b.id)).toEqual(["E_btc_qqq"]);
    expect(payload.rule_version).toBe("structure-rules-v1");
  });

  it("pivots：固定三级，疑似拐点为占位", () => {
    const { payload, cadence_s } = parseEnvelope("pivots", rawFixture("pivots"));
    expect(cadence_s).toBe(900);
    expect(payload.levels.map((l) => l.level)).toEqual([...PIVOT_LEVELS]);
    expect(payload.levels.map((l) => l.confirmed.length)).toEqual([5, 4, 2]);
    expect(payload.suspected).toMatchObject({ available: false, reason: "第 5 期", models: [], combos: null });
  });

  it("sentinels：事件按时间降序，六个类别的 24h 计数齐全", () => {
    const { payload } = parseEnvelope("sentinels", rawFixture("sentinels"));
    const times = payload.events.map((e) => e.ts_ms);
    expect(times).toEqual([...times].sort((a, b) => b - a));
    expect(payload.events.length).toBeLessThanOrEqual(MAX_BLOCK_EVENTS);
    expect(payload.counts_24h.map((c) => c.cat)).toEqual([...SENTINEL_CATS]);
    expect(payload.events.some((e) => e.context === null || typeof e.context === "string")).toBe(true);
  });
});

describe("P2 新块 · 严格性", () => {
  it("range：阶段号、阶段代码、方向、量能分档、助推因子 id 都受枚举约束", () => {
    const cases: readonly ((p: Json) => void)[] = [
      (p) => (((p["wave"] as Json)["wave"] as Json)["phase"] = PHASE_CODES.length + 1),
      (p) => (((p["wave"] as Json)["wave"] as Json)["phase"] = 1.5),
      (p) => (((p["wave"] as Json)["wave"] as Json)["phase_code"] = "moon"),
      (p) => (((p["wave"] as Json)["wave"] as Json)["dir"] = 2),
      (p) => (((p["range_1h"] as Json)["breakout"] as Json)["vol_tag"] = "huge"),
      (p) => (((p["range_1h"] as Json)["breakout"] as Json)["dir"] = 0),
      (p) => ((((p["wave"] as Json)["boosters"] as Json[])[0] as Json)["id"] = "X_unknown"),
      (p) => ((p["range_4h"] as Json)["dev_state"] = "floating"),
    ];
    for (const [index, mutate] of cases.entries()) {
      const payload = payloadOf("range");
      mutate(payload);
      expect(accepts("range", payload), `第 ${index} 个用例`).toBe(false);
    }
  });

  it("range：可空字段的键必须存在；null 阶段与无箱体都能解析", () => {
    const missing = payloadOf("range");
    delete (missing["range_1h"] as Json)["breakout"];
    expect(accepts("range", missing)).toBe(false);

    const waiting = payloadOf("range");
    const wave = waiting["wave"] as Json;
    wave["wave"] = { dir: 0, phase: null, phase_code: null, phase_label: "等待新箱体", tip: "" };
    wave["range"] = null;
    wave["phase_duration"] = { cur_h: null, median_h: null, n: 0 };
    expect(accepts("range", waiting)).toBe(true);
  });

  it("pivots：拐点类型、级别、周期受枚举约束；pending 可为 null", () => {
    const level = (p: Json): Json => (p["levels"] as Json[])[0] as Json;
    for (const mutate of [
      (p: Json) => (((level(p)["confirmed"] as Json[])[0] as Json)["kind"] = "flat"),
      (p: Json) => (level(p)["level"] = "huge"),
      (p: Json) => (level(p)["timeframe"] = "15m"),
      (p: Json) => (level(p)["n"] = 0),
    ]) {
      const payload = payloadOf("pivots");
      mutate(payload);
      expect(accepts("pivots", payload)).toBe(false);
    }
    const noPending = payloadOf("pivots");
    level(noPending)["pending"] = null;
    level(noPending)["unit_usd"] = null;
    level(noPending)["confirmed"] = [];
    expect(accepts("pivots", noPending)).toBe(true);
  });

  it("sentinels：id 格式、严重度、类别、方向、明细元组长度受约束；最多 40 条", () => {
    const first = (p: Json): Json => (p["events"] as Json[])[0] as Json;
    for (const mutate of [
      (p: Json) => (first(p)["id"] = "XYZ"),
      (p: Json) => (first(p)["severity"] = "critical"),
      (p: Json) => (first(p)["cat"] = "macro"),
      (p: Json) => (first(p)["dir"] = 3),
      (p: Json) => (first(p)["kv"] = [["只有键"]]),
      (p: Json) => (first(p)["title"] = ""),
      (p: Json) => delete first(p)["context"],
    ]) {
      const payload = payloadOf("sentinels");
      mutate(payload);
      expect(accepts("sentinels", payload)).toBe(false);
    }
    const tooMany = payloadOf("sentinels");
    const template = first(tooMany);
    tooMany["events"] = Array.from({ length: MAX_BLOCK_EVENTS + 1 }, (_, i) => ({
      ...template,
      id: i.toString(16).padStart(16, "0"),
    }));
    expect(accepts("sentinels", tooMany)).toBe(false);

    const nullable = payloadOf("sentinels");
    first(nullable)["context"] = null;
    first(nullable)["price"] = null;
    expect(accepts("sentinels", nullable)).toBe(true);
  });

  it("新块同样先做版本检查", () => {
    for (const block of ["range", "pivots", "sentinels"] as const) {
      const raw = { ...(clone(rawFixture(block)) as Json), schema_version: `${block}-2.0` };
      expect(() => parseEnvelope(block, raw), block).toThrow(SchemaVersionError);
    }
  });
});

describe("ladder-1.1 · 向后兼容", () => {
  it("1.1 夹具：past 的条目都带发生时刻与方向，view_pct 来自块", () => {
    const { payload, schema_version } = parseEnvelope("ladder", rawFixture("ladder"));
    expect(schema_version).toBe("ladder-1.1");
    expect(payload.view_pct).toBe(15);
    expect(payload.past.length).toBeGreaterThan(0);
    for (const item of payload.past) {
      expect(item.time_ms).not.toBeNull();
      expect(item.dir).not.toBeNull();
    }
    expect(payload.upcoming.every((item) => item.time_ms === null && item.dir === null)).toBe(true);
    expect(payload.categories.filter((c) => c.side === "past").map((c) => c.id)).toEqual([
      "div_trap",
      "pivot",
      "breakout",
    ]);
  });

  it("1.0 的 payload 仍能解析：缺的三个键取默认值", () => {
    const { payload, schema_version } = parseEnvelope("ladder", rawLegacyFixture("ladder-1.0"));
    expect(schema_version).toBe("ladder-1.0");
    expect(payload.view_pct).toBe(DEFAULT_VIEW_PCT);
    expect(payload.past).toEqual([]);
    expect(payload.upcoming.length).toBeGreaterThan(0);
    expect(payload.upcoming.every((item) => item.time_ms === null && item.dir === null)).toBe(true);
  });

  it("新键给了就要合法：方向只能是 1 / -1 / 0 / null，view_pct 必须为正", () => {
    const badDir = payloadOf("ladder");
    ((badDir["past"] as Json[])[0] as Json)["dir"] = 2;
    expect(accepts("ladder", badDir)).toBe(false);
    const badView = payloadOf("ladder");
    badView["view_pct"] = 0;
    expect(accepts("ladder", badView)).toBe(false);
  });
});

import { describe, expect, it } from "vitest";

import { rawFixture } from "../test/fixtures.ts";
import {
  CEX_VENUES,
  ENVELOPE_SCHEMAS,
  HL_GROUPS,
  LIQ_PROFILE_IDS,
  MAX_LAYER_CELLS,
  PANORAMA_VIEW_IDS,
  QUADRANT_IDS,
  SchemaVersionError,
  TERMINAL_BLOCK_NAMES,
  parseEnvelope,
} from "./index.ts";

type Json = Record<string, unknown>;

const P3_BLOCKS = [
  "hl_positions",
  "cex_positions",
  "liq_est",
  "panorama",
  "chain_ladder",
  "chain_sentinels",
] as const;
type P3Block = (typeof P3_BLOCKS)[number];

/** 取一份可随意改动的原始 payload。 */
function payloadOf(block: P3Block): Json {
  return (structuredClone(rawFixture(block)) as { payload: Json }).payload;
}

function accepts(block: P3Block, payload: Json): boolean {
  const raw = { ...(structuredClone(rawFixture(block)) as Json), payload };
  return ENVELOPE_SCHEMAS[block].safeParse(raw).success;
}

const at = (value: unknown, index = 0): Json => (value as Json[])[index] as Json;

/** 逐个改坏一份合法 payload，断言都会被拒绝。 */
function rejectsAll(block: P3Block, mutations: readonly ((p: Json) => unknown)[]): void {
  for (const [index, mutate] of mutations.entries()) {
    const payload = payloadOf(block);
    mutate(payload);
    expect(accepts(block, payload), `${block} 第 ${index} 个用例`).toBe(false);
  }
}

describe("P3 新块 · 夹具内容", () => {
  it("终端页的块清单包含六个新块", () => {
    expect(TERMINAL_BLOCK_NAMES).toEqual(expect.arrayContaining([...P3_BLOCKS]));
  });

  it("块里没有完整钱包地址", () => {
    for (const block of P3_BLOCKS) {
      expect(JSON.stringify(rawFixture(block)), block).not.toMatch(/0x[0-9a-fA-F]{40}/);
    }
  });

  it("hl_positions：四象限 4 行、群体 5 行，顺序固定", () => {
    const { payload } = parseEnvelope("hl_positions", rawFixture("hl_positions"));
    expect(payload.coverage.state).toBe("ok");
    expect(payload.quadrants?.map((q) => q.id)).toEqual([...QUADRANT_IDS]);
    expect(payload.tags.map((t) => t.tag)).toEqual([...HL_GROUPS]);
    expect(payload.liq_map?.magnet?.label).toBe("up");
  });

  it("cex_positions：场所顺序固定，积累中的场所没有批次", () => {
    const { payload, cadence_s } = parseEnvelope("cex_positions", rawFixture("cex_positions"));
    expect(cadence_s).toBe(300);
    expect(payload.batches.map((b) => b.venue)).toEqual([...CEX_VENUES]);
    const okx = payload.batches[2];
    expect([okx?.state, okx?.items, okx?.lots]).toEqual(["warming", [], null]);
  });

  it("liq_est：两档参数，未校准时没有任何金额", () => {
    const { payload } = parseEnvelope("liq_est", rawFixture("liq_est"));
    expect(payload.profiles.map((p) => p.id)).toEqual([...LIQ_PROFILE_IDS]);
    expect(payload.calibration.status).toBe("uncalibrated");
    expect(payload.profiles.flatMap((p) => p.bands).every((b) => b.amount_m === null)).toBe(true);
    expect(payload.swept.every((s) => s.model_usd_m === null)).toBe(true);
  });

  it("panorama：六个视图，泳道长度等于列数，1h 视图没有四象限层", () => {
    const { payload } = parseEnvelope("panorama", rawFixture("panorama"));
    expect(payload.views.map((v) => v.id)).toEqual([...PANORAMA_VIEW_IDS]);
    for (const view of payload.views) {
      expect(view.lanes.cvd_btc, view.id).toHaveLength(view.cols);
      expect(view.lanes.oi_btc, view.id).toHaveLength(view.cols);
    }
    expect(payload.views[0]?.quad).toBeNull();
  });

  it("chain_ladder / chain_sentinels：类别 id 不与 ladder 块重名；上下文句可有可无", () => {
    const own = parseEnvelope("chain_ladder", rawFixture("chain_ladder")).payload.categories;
    const base = parseEnvelope("ladder", rawFixture("ladder")).payload.categories;
    const ids = new Set(base.map((c) => c.id));
    expect(own.filter((c) => ids.has(c.id))).toEqual([]);
    const { payload } = parseEnvelope("chain_sentinels", rawFixture("chain_sentinels"));
    const contexts = new Set(payload.events.map((e) => e.context === null));
    expect([...contexts].sort()).toEqual([false, true]);
  });
});

describe("P3 新块 · 严格性", () => {
  it("hl_positions：地址只收截断形式，枚举、行数与取值范围受约束", () => {
    rejectsAll("hl_positions", [
      (p) => (at(p["smart_events"])["addr_short"] = `0x${"a".repeat(40)}`),
      (p) => (at(p["smart_events"])["action"] = "hold"),
      (p) => (at(p["smart_events"])["tag"] = "whale"),
      (p) => delete at(p["smart_events"])["liq_px"],
      (p) => (p["quadrants"] = (p["quadrants"] as Json[]).slice(1)),
      (p) => (p["tags"] = []),
      (p) => ((p["coverage"] as Json)["oi_basis"] = "one_sided"),
      (p) => (((p["liq_map"] as Json)["magnet"] as Json)["bias"] = 1.2),
      (p) => (at(p["cost_bands"])["state_code"] = "unknown"),
    ]);
  });

  it("hl_positions：普查阶段几张图都可以是 null", () => {
    const payload = payloadOf("hl_positions");
    const coverage = { ...(payload["coverage"] as Json), pct: null, state: "census" };
    const census = { coverage, liq_map: null, quadrants: null, net_upnl_pct: null, cost_bands: null };
    expect(accepts("hl_positions", { ...payload, ...census })).toBe(true);
  });

  it("cex_positions：倾向表 7 行、批次状态与 id 格式受约束", () => {
    const batch = (p: Json): Json => at(at(p["batches"])["items"]);
    rejectsAll("cex_positions", [
      (p) => ((p["tilt"] as Json)["rows"] = ((p["tilt"] as Json)["rows"] as Json[]).slice(1)),
      (p) => (batch(p)["status"] = "moon"),
      (p) => (batch(p)["id"] = "kraken:long:1"),
      (p) => (batch(p)["cleared_reason"] = "liquidated"),
      (p) => (batch(p)["retained_pct"] = 101),
      (p) => delete batch(p)["hl_resonance"],
      (p) => (p["batches"] = []),
    ]);
  });

  it("liq_est：强度 0–100，两档固定，口径说明必填", () => {
    rejectsAll("liq_est", [
      (p) => (at(at(p["profiles"])["bands"])["rel"] = 100.5),
      (p) => (at(at(p["profiles"])["bands"])["strength"] = "low"),
      (p) => (p["profiles"] = [at(p["profiles"])]),
      (p) => (p["disclaimer"] = ""),
      (p) => ((p["calibration"] as Json)["status"] = "ok"),
    ]);
  });

  it("panorama：单元是定长元组，每层至多 1,200 个", () => {
    const net = (p: Json): Json => at(p["views"])["net"] as Json;
    rejectsAll("panorama", [
      (p) => (net(p)["cells"] = [[0, 97_000]]),
      (p) => (net(p)["cells"] = [[0.5, 97_000, 1]]),
      (p) => (net(p)["cells"] = Array.from({ length: MAX_LAYER_CELLS + 1 }, (_, i) => [0, i, 1])),
      (p) => ((at(p["views"])["big"] as Json)["cells"] = [[0, 97_000, 4, 1, 1]]),
      (p) => (at(p["views"])["id"] = "30d"),
      (p) => (p["views"] = (p["views"] as Json[]).slice(1)),
    ]);
    const noLayers = payloadOf("panorama");
    Object.assign(at(noLayers["views"]), { net: null, hl: null, big: null });
    expect(accepts("panorama", noLayers)).toBe(true);
  });

  it("新块同样先做版本检查", () => {
    for (const block of P3_BLOCKS) {
      const raw = { ...(structuredClone(rawFixture(block)) as Json), schema_version: `${block}-2.0` };
      expect(() => parseEnvelope(block, raw), block).toThrow(SchemaVersionError);
    }
  });
});

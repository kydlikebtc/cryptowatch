import { describe, expect, it } from "vitest";
import type { z } from "zod";

import { blockFixture, jsonSchema, p6Fixture, rawFixture, rawLegacyFixture, rawP6Fixture } from "../test/fixtures.ts";
import {
  BaselineRowSchema,
  BreakoutSchema,
  CALIBRATION_GAPS,
  CalibrationProgressSchema,
  DualRowSchema,
  DualRulesSchema,
  ENVELOPE_SCHEMAS,
  EVIDENCE_VERDICTS,
  EntrySideSchema,
  EvidenceWindowSchema,
  FACTOR_KEYS,
  FactorEvidenceSchema,
  FactorRowSchema,
  GroupFlowSchema,
  HL_ENTRY_GAPS,
  HlEntryStatsSchema,
  LiqCalibrationSchema,
  MAX_SCORE_REPLAYED,
  OutcomeSchema,
  PanoramaViewSchema,
  PivotContextSchema,
  PivotPointSchema,
  RangeInfoSchema,
  SAMPLE_MIN_N,
  ScoreBlockSchema,
  ScoreViewSchema,
  ScorerEvidenceSchema,
  SentinelStatsBlockSchema,
  ShadowTrackSchema,
  SpotRowSchema,
  SqueezeBlockSchema,
  SqueezeCandidateSchema,
  StageEdgeSchema,
  StagePerfSchema,
  TagGroupSchema,
  TrackedBreakoutSchema,
  UnpairedRowSchema,
  VersionTrackSchema,
  parseEnvelope,
} from "./index.ts";
import type { BlockName, EnvelopeByBlock } from "./index.ts";

type Json = Record<string, unknown>;
interface ModelSchema {
  readonly properties: Record<string, Json>;
  readonly required: readonly string[];
}

const VERSIONS = {
  range: ["1.0", "1.1"],
  pivots: ["1.1", "1.2"],
  derivatives: ["1.1", "1.2"],
  panorama: ["1.0", "1.1"],
  hl_positions: ["1.0", "1.1"],
  liq_est: ["1.0", "1.1"],
  squeeze: ["1.1", "1.2"],
  score: ["1.0", "1.1"],
  sentinel_stats: ["1.0", "1.1"],
  chain_sentinel_stats: ["1.0", "1.1"],
} as const satisfies Partial<Record<BlockName, readonly [string, string]>>;
type Upgraded = keyof typeof VERSIONS;
const UPGRADED = Object.keys(VERSIONS) as Upgraded[];

/** 旧版本的夹具（已过 zod）。 */
const legacy = <N extends Upgraded>(block: N): EnvelopeByBlock[N]["payload"] =>
  parseEnvelope(block, rawLegacyFixture(`${block}-${VERSIONS[block][0]}`)).payload;

function modelSchema(block: BlockName, name: string): ModelSchema {
  const { $defs } = jsonSchema(block) as { $defs: Record<string, ModelSchema> };
  const found = $defs[name];
  if (!found) throw new Error(`${block} 的 JSON Schema 里没有 ${name}`);
  return found;
}

const rows = (value: unknown): Json[] => value as Json[];
const payloadOf = (raw: unknown): Json => (raw as { payload: Json }).payload;
const ok = (schema: z.ZodType, value: unknown): boolean => schema.safeParse(value).success;

/** 找到夹具里第一个满足条件的项；找不到就是样例变了，直接报错。 */
function pick<T>(list: readonly T[], test: (item: T) => boolean): T {
  const found = list.find(test);
  if (found === undefined) throw new Error("夹具里没有符合条件的样例");
  return found;
}

describe("P6 · 与 JSON Schema 逐键一致", () => {
  // 新模型，以及加了键的旧模型：[块, 契约里的名字, zod]。
  it.each([
    ["range", "TrackedBreakout", TrackedBreakoutSchema],
    ["range", "RangeInfo", RangeInfoSchema],
    ["range", "Breakout", BreakoutSchema],
    ["pivots", "PivotContext", PivotContextSchema],
    ["pivots", "PivotPoint", PivotPointSchema],
    ["derivatives", "SpotRow", SpotRowSchema],
    ["panorama", "PanoramaView", PanoramaViewSchema],
    ["panorama", "HlEntryStats", HlEntryStatsSchema],
    ["panorama", "EntrySide", EntrySideSchema],
    ["hl_positions", "GroupFlow", GroupFlowSchema],
    ["hl_positions", "TagGroup", TagGroupSchema],
    ["liq_est", "CalibrationProgress", CalibrationProgressSchema],
    ["liq_est", "LiqCalibration", LiqCalibrationSchema],
    ["squeeze", "SqueezeCandidate", SqueezeCandidateSchema],
    ["squeeze", "DualRow", DualRowSchema],
    ["squeeze", "DualRules", DualRulesSchema],
    ["squeeze", "UnpairedRow", UnpairedRowSchema],
    ["squeeze", "Outcome", OutcomeSchema],
    ["squeeze", "StageEdge", StageEdgeSchema],
    ["squeeze", "StagePerf", StagePerfSchema],
    ["squeeze", "SqueezeBlock", SqueezeBlockSchema],
    ["score", "EvidenceWindow", EvidenceWindowSchema],
    ["score", "FactorEvidence", FactorEvidenceSchema],
    ["score", "ScorerEvidence", ScorerEvidenceSchema],
    // 定长元组里的对象，contract.test.ts 的遍历只比长度，键在这里比。
    ["score", "VersionTrack", VersionTrackSchema],
    ["score", "ShadowTrack", ShadowTrackSchema],
    ["score", "FactorRow", FactorRowSchema],
    ["score", "ScoreView", ScoreViewSchema],
    ["score", "ScoreBlock", ScoreBlockSchema],
    ["sentinel_stats", "BaselineRow", BaselineRowSchema],
    ["chain_sentinel_stats", "BaselineRow", BaselineRowSchema],
  ] as const)("%s · %s", (block, name, schema) => {
    const { properties, required } = modelSchema(block, name);
    expect(Object.keys(schema.shape).sort()).toEqual(Object.keys(properties).sort());
    expect([...required].sort()).toEqual(Object.keys(properties).sort());
  });

  it("枚举与上限和契约相同", () => {
    const itemEnum = (node: Json | undefined): unknown => (node?.["items"] as Json | undefined)?.["enum"];
    expect(itemEnum(modelSchema("liq_est", "CalibrationProgress").properties["blocked_by"])).toEqual([...CALIBRATION_GAPS]);
    expect(modelSchema("score", "FactorEvidence").properties["verdict"]?.["enum"]).toEqual([...EVIDENCE_VERDICTS]);
    const gap = rows(modelSchema("panorama", "PanoramaView").properties["hl_entry_gap"]?.["anyOf"]);
    expect(gap[0]?.["enum"]).toEqual([...HL_ENTRY_GAPS]);
    expect(modelSchema("score", "ScoreBlock").properties["replayed"]?.["maxItems"]).toBe(MAX_SCORE_REPLAYED);
    const missing = rows(modelSchema("squeeze", "SqueezeCandidate").properties["missing_factors"]?.["anyOf"]);
    expect(itemEnum(missing[0])).toEqual([...FACTOR_KEYS]);
  });
});

describe("P6 · 版本", () => {
  it.each(UPGRADED)("%s 的现行夹具已升级，内容不丢失；旧版夹具仍能打开", (block) => {
    const [before, now] = VERSIONS[block];
    const raw = rawFixture(block);
    const parsed = parseEnvelope(block, raw);
    expect(parsed.schema_version).toBe(`${block}-${now}`);
    expect(parsed).toEqual(raw);
    expect(parseEnvelope(block, rawLegacyFixture(`${block}-${before}`)).schema_version).toBe(`${block}-${before}`);
  });

  it("range 的另一份夹具（新箱体 + 上次破位仍在跟踪）内容不丢失", () => {
    expect(p6Fixture("range")).toEqual(rawP6Fixture("range"));
    expect(p6Fixture("range").payload.range_1h.prior_breakout?.breakout.tp1_on_break_bar).toBe(true);
  });
});

describe("P6 · 旧快照的新键取「不知道」，不取 0", () => {
  it("箱体与拐点", () => {
    const { range_4h, range_1h } = legacy("range");
    expect([range_4h.prior_breakout, range_1h.prior_breakout]).toEqual([null, null]);
    expect(range_1h.breakout?.tp1_on_break_bar).toBeNull();
    const points = legacy("pivots").levels.flatMap((level) => level.confirmed);
    expect(points.length).toBeGreaterThan(0);
    for (const point of points) expect(point.context).toBeNull();
  });

  it("挂单墙、全景图", () => {
    for (const row of legacy("derivatives").spot) expect(row.wall_covered_pct).toBeNull();
    for (const view of legacy("panorama").views) expect(view).toMatchObject({ live_candle: null, hl_entry: null, hl_entry_gap: null });
  });

  it("链上群体与校准进度", () => {
    const { tags } = legacy("hl_positions");
    expect(tags.length).toBeGreaterThan(0);
    const added = Object.keys(TagGroupSchema.shape).slice(4);
    expect(added).toHaveLength(10);
    for (const group of tags) expect(group).toMatchObject(Object.fromEntries(added.map((key) => [key, null])));
    const { calibration, swept } = legacy("liq_est");
    expect(calibration.progress).toBeNull();
    expect(swept.length).toBeGreaterThan(0);
    for (const row of swept) expect(row).toMatchObject({ end_ms: null, px_lo: null, px_hi: null });
  });

  it("妖币雷达：缺不缺因子不知道，而不是「都有」", () => {
    const { candidates, dual, rules, signals, stage_perf, unpaired } = legacy("squeeze");
    for (const row of candidates) expect(row.missing_factors).toBeNull();
    for (const row of dual) expect(row.price_diff_pct).toBeNull();
    expect(rules.dual.max_price_diff_pct).toBeNull();
    const outcomes = signals.flatMap((row) => Object.values(row.outcomes)).filter((item) => item !== null);
    expect(outcomes.length).toBeGreaterThan(0);
    for (const item of outcomes) expect(item).toMatchObject({ btc_ret_pct: null, peers_ret_pct: null });
    expect(stage_perf.length).toBeGreaterThan(0);
    for (const row of stage_perf) expect(row.edges).toEqual([]);
    expect(unpaired).toEqual([]);
  });

  it("评分与事后表现", () => {
    const score = legacy("score");
    expect(score).toMatchObject({ shadow_track: null, replayed: [] });
    expect([score.live.evidence, score.shadow?.evidence]).toEqual([null, null]);
    for (const row of score.factors) expect(row).toMatchObject({ evidence: null, prior_sign: null });
    // 块级那一套是因子表用的，不能拿来冒充评分绑定的那一套
    expect(score.factor_set_version).not.toBe("");
    expect([score.live.factor_set_version, score.shadow?.factor_set_version]).toEqual([null, null]);
    for (const block of ["sentinel_stats", "chain_sentinel_stats"] as const) {
      expect(new Set(legacy(block).baseline.map((row) => row.source)), block).toEqual(new Set(["live"]));
    }
  });
});

describe("P6 · 样例覆盖页面要画的每一种状态", () => {
  it("未收盘那一根紧贴右边界；加仓统计有「没有 / 单侧 / 两侧」", () => {
    const { views } = blockFixture("panorama").payload;
    for (const view of views.filter((item) => item.id !== "1h")) {
      expect(view.live_candle?.[0], view.id).toBe((view.candles.at(-1)?.[0] ?? 0) + view.col_ms);
    }
    const sides = views.map(({ hl_entry }) => (hl_entry ? [hl_entry.long, hl_entry.short].filter(Boolean).length : 0));
    expect(new Set(sides)).toEqual(new Set([0, 1, 2]));
    for (const view of views) expect(view.hl_entry === null, view.id).toBe(view.hl_entry_gap !== null);
    const since = views.map((view) => (view.hl_entry?.since_ms ?? view.start_ms) > view.start_ms);
    expect(new Set(since), "有的窗口从左边界起，有的从半路起").toEqual(new Set([false, true]));
  });

  it("因子有「没有预设方向」的；两版评分绑定的因子集不同", () => {
    const { factors, live, shadow } = blockFixture("score").payload;
    expect(new Set(factors.map((row) => row.prior_sign))).toEqual(new Set([-1, 0, 1]));
    expect(live.factor_set_version).not.toBe(shadow?.factor_set_version);
  });

  it("证据的四种结论都有，也有没做过检验的因子", () => {
    const verdicts = new Set(blockFixture("score").payload.factors.map((row) => row.evidence?.verdict ?? null));
    expect(verdicts).toEqual(new Set([...EVIDENCE_VERDICTS, null]));
  });
});

/** 一条校验规则：合法的值，与只改坏一处的值。 */
interface Rule {
  readonly name: string;
  readonly schema: z.ZodType;
  readonly good: unknown;
  readonly bad: Json;
}

function boxRules(): readonly Rule[] {
  const outside = blockFixture("range").payload.range_1h;
  const boxed = p6Fixture("range").payload.range_1h;
  const prior = boxed.prior_breakout!;
  const { range, breakout } = prior;
  const context = pick(
    blockFixture("pivots").payload.levels.flatMap((level) => level.confirmed),
    (point) => typeof point.context?.liq_long_usd_m === "number",
  ).context!;
  const blank = Object.fromEntries(Object.keys(context).map((key) => [key, null]));
  return [
    { name: "没有箱体时 prior_breakout 必为 null", schema: RangeInfoSchema, good: outside, bad: { prior_breakout: prior } },
    { name: "箱体的离开方向与破位方向一致", schema: TrackedBreakoutSchema, good: prior, bad: { range: { ...range, exit_dir: 1 } } },
    {
      name: "破位时刻等于箱体结束时刻",
      schema: TrackedBreakoutSchema,
      good: prior,
      bad: { breakout: { ...breakout, brk_ms: breakout.brk_ms + 1 } },
    },
    { name: "盘面七项不能全为 null", schema: PivotContextSchema, good: { ...blank, funding_pctile: 0 }, bad: { funding_pctile: null } },
    { name: "两个强平额同有同无", schema: PivotContextSchema, good: context, bad: { liq_short_usd_m: null } },
    { name: "费率分位不超过 100", schema: PivotContextSchema, good: context, bad: { funding_pctile: 100.1 } },
    { name: "挂单墙范围大于 0", schema: SpotRowSchema, good: blockFixture("derivatives").payload.spot[0], bad: { wall_covered_pct: 0 } },
  ];
}

function chainRules(): readonly Rule[] {
  const view = pick(blockFixture("panorama").payload.views, (item) => Boolean(item.hl_entry?.long && item.hl_entry.short));
  const candle = view.live_candle!;
  const entry = view.hl_entry!;
  const group = blockFixture("hl_positions").payload.tags[0]!;
  const longOnly = { ...group, long_n: group.n, short_n: 0, short_avg_px: null, short_win_pct: null };
  const shortOnly = { ...group, long_n: 0, short_n: group.n, long_avg_px: null, long_win_pct: null };
  const { calibration } = blockFixture("liq_est").payload;
  const progress = calibration.progress!;
  const passed = { ...calibration, status: "calibrated", progress: { ...progress, blocked_by: [] } };
  return [
    {
      name: "未收盘那一根从视图右边界开盘",
      schema: PanoramaViewSchema,
      good: view,
      bad: { live_candle: [candle[0] - view.col_ms, ...candle.slice(1)] },
    },
    { name: "加仓统计至少一侧有值", schema: HlEntryStatsSchema, good: { ...entry, short: null }, bad: { long: null } },
    { name: "户数不到下限的一侧应为 null", schema: HlEntryStatsSchema, good: { ...entry, min_addresses: null }, bad: { min_addresses: 1_000 } },
    { name: "有统计就没有「为什么没有」", schema: PanoramaViewSchema, good: view, bad: { hl_entry_gap: "few_addresses" } },
    { name: "没有统计的原因只有三种", schema: PanoramaViewSchema, good: { ...view, hl_entry: null, hl_entry_gap: "mark_stale" }, bad: { hl_entry_gap: "other" } },
    {
      name: "统计的起点不早于左边界",
      schema: PanoramaViewSchema,
      good: { ...view, hl_entry: { ...entry, since_ms: view.start_ms } },
      bad: { hl_entry: { ...entry, since_ms: view.start_ms - 1 } },
    },
    {
      name: "统计的起点早于右边界",
      schema: PanoramaViewSchema,
      good: { ...view, hl_entry: { ...entry, since_ms: null } },
      bad: { hl_entry: { ...entry, since_ms: view.start_ms + view.cols * view.col_ms } },
    },
    { name: "给了一侧就至少有一户", schema: EntrySideSchema, good: entry.long, bad: { n: 0 } },
    { name: "两侧户数同有同无", schema: TagGroupSchema, good: { ...group, long_n: null, short_n: null }, bad: { long_n: 1 } },
    { name: "没有空头就没有空头均价", schema: TagGroupSchema, good: longOnly, bad: { short_avg_px: 97_000 } },
    { name: "没有空头就没有浮盈占比，不给 0%", schema: TagGroupSchema, good: longOnly, bad: { short_win_pct: 0 } },
    { name: "没有多头就没有多头均价与占比", schema: TagGroupSchema, good: shortOnly, bad: { long_win_pct: 0 } },
    { name: "两侧户数合计等于 n", schema: TagGroupSchema, good: group, bad: { long_n: (group.long_n ?? 0) + 1 } },
    { name: "没通过的原因按固定顺序", schema: CalibrationProgressSchema, good: progress, bad: { blocked_by: ["volatile_days", "days"] } },
    { name: "没通过的原因不重复", schema: CalibrationProgressSchema, good: progress, bad: { blocked_by: ["days", "days"] } },
    { name: "校准过就没有障碍", schema: LiqCalibrationSchema, good: passed, bad: { progress } },
  ];
}

function squeezeRules(): readonly Rule[] {
  const block = blockFixture("squeeze").payload;
  const row = block.unpaired[0]!;
  const near = { ...row, sym: "NEAR", price_diff_pct: -20 };
  const perf = pick(block.stage_perf, (item) => (item.edges[0]?.n ?? 0) >= SAMPLE_MIN_N);
  const edge = perf.edges[0]!;
  const filled = perf.by_window[0]!.filled;
  const candidate = block.candidates[0]!;
  const loose = { ...block, rules: { ...block.rules, dual: { ...block.rules.dual, max_price_diff_pct: null } } };
  return [
    { name: "缺输入的因子升序", schema: SqueezeCandidateSchema, good: { ...candidate, missing_factors: ["f2", "f3"] }, bad: { missing_factors: ["f3", "f2"] } },
    { name: "缺输入的因子不重复", schema: SqueezeCandidateSchema, good: { ...candidate, missing_factors: [] }, bad: { missing_factors: ["f2", "f2"] } },
    { name: "没配对的按价差绝对值降序", schema: SqueezeBlockSchema, good: { ...block, unpaired: [row, near] }, bad: { unpaired: [near, row] } },
    { name: "没配对的不能又出现在双所比对里", schema: SqueezeBlockSchema, good: block, bad: { unpaired: [{ ...row, sym: block.dual[0]!.sym }] } },
    {
      name: "价差不小于阈值；刚超过一点的舍入后等于阈值，仍算数",
      schema: SqueezeBlockSchema,
      good: { ...block, unpaired: [{ ...row, price_diff_pct: 5 }] },
      bad: { unpaired: [{ ...row, price_diff_pct: 4.9999 }] },
    },
    { name: "没有阈值就不比（旧规则）", schema: SqueezeBlockSchema, good: { ...loose, unpaired: [{ ...row, price_diff_pct: 0.1 }] }, bad: { rules: block.rules } },
    { name: "样本不足 30 不给差值", schema: StageEdgeSchema, good: { ...edge, vs_peers_pct: null }, bad: { n: SAMPLE_MIN_N - 1 } },
    { name: "基准差的窗口升序不重复", schema: StagePerfSchema, good: perf, bad: { edges: [edge, edge] } },
    { name: "基准差的样本不超过已回填", schema: StagePerfSchema, good: { ...perf, edges: [{ ...edge, n: filled }] }, bad: { edges: [{ ...edge, n: filled + 1 }] } },
    { name: "基准差的窗口要在统计窗口里", schema: StagePerfSchema, good: { ...perf, edges: [] }, bad: { edges: [{ ...edge, window_h: 12 }] } },
  ];
}

function scoreRules(): readonly Rule[] {
  const block = blockFixture("score").payload;
  const evidence = pick(block.factors, (row) => (row.evidence?.windows.length ?? 0) > 1).evidence!;
  const cell = evidence.windows[0]!;
  const track = block.shadow_track!;
  const [live, shadow] = track.rows;
  const [first, second] = [block.replayed[0]!, block.replayed[1]!];
  const many = Array.from({ length: MAX_SCORE_REPLAYED + 1 }, (_, i) => ({ ...first, ts_ms: i }));
  return [
    { name: "同号折数不超过总折数", schema: EvidenceWindowSchema, good: { ...cell, same_sign_folds: cell.folds }, bad: { same_sign_folds: cell.folds + 1 } },
    { name: "秩相关在 [-1, 1]", schema: EvidenceWindowSchema, good: { ...cell, ic: -1 }, bad: { ic: -1.01 } },
    { name: "有结论就要有窗口", schema: FactorEvidenceSchema, good: { verdict: "insufficient", windows: [] }, bad: { verdict: "supports" } },
    { name: "因子证据的窗口升序", schema: FactorEvidenceSchema, good: evidence, bad: { windows: [...evidence.windows].reverse() } },
    { name: "版本证据的窗口升序", schema: ScorerEvidenceSchema, good: { ...block.live.evidence, windows: [] }, bad: { windows: [cell, cell] } },
    { name: "没有分数的格不超过总格数", schema: VersionTrackSchema, good: shadow, bad: { null_slots: shadow.slots + 1 } },
    { name: "样本不足 30 不给顺向收益", schema: VersionTrackSchema, good: live, bad: { filled_24h: SAMPLE_MIN_N - 1 } },
    { name: "影子对照恰好两行", schema: ShadowTrackSchema, good: track, bad: { rows: [live] } },
    { name: "两行依次是线上、影子", schema: ScoreBlockSchema, good: block, bad: { shadow_track: { ...track, rows: [shadow, live] } } },
    { name: "没有影子版本就没有对照", schema: ScoreBlockSchema, good: { ...block, shadow_track: null }, bad: { shadow: null, shadow_track: track } },
    { name: "补算的分数升序", schema: ScoreBlockSchema, good: { ...block, replayed: [first, second] }, bad: { replayed: [second, first] } },
    { name: "补算的分数与历史不重叠", schema: ScoreBlockSchema, good: { ...block, replayed: [] }, bad: { replayed: [block.history[0]] } },
    { name: "补算的分数最多 180 点", schema: ScoreBlockSchema, good: { ...block, replayed: many.slice(1) }, bad: { replayed: many } },
  ];
}

function statsRules(): readonly Rule[] {
  const block = blockFixture("sentinel_stats").payload;
  const live = block.baseline[0]!;
  const replay = { ...live, source: "replay" };
  return [
    {
      name: "基准的（来源, 周期, 窗口）唯一",
      schema: SentinelStatsBlockSchema,
      good: { ...block, baseline: [live, replay] },
      bad: { baseline: [live, live] },
    },
    { name: "基准的来源只有线上与回放", schema: BaselineRowSchema, good: replay, bad: { source: "paper" } },
  ];
}

describe("P6 · 每条校验规则正反各一例", () => {
  it.each([...boxRules(), ...chainRules(), ...squeezeRules(), ...scoreRules(), ...statsRules()].map((rule) => [rule.name, rule] as const))(
    "%s",
    (_, { schema, good, bad }) => {
      expect(ok(schema, good), "正例").toBe(true);
      expect(ok(schema, { ...(good as Json), ...bad }), "反例").toBe(false);
    },
  );

  it("规则在整块解析时同样生效", () => {
    const envelope = structuredClone(rawFixture("score"));
    const track = payloadOf(envelope)["shadow_track"] as Json;
    track["rows"] = [...rows(track["rows"])].reverse();
    expect(ok(ENVELOPE_SCHEMAS.score, envelope)).toBe(false);
  });
});

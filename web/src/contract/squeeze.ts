import { z } from "zod";

import {
  CrossPrioSchema,
  EpochMs,
  ExchangeSchema,
  NonEmptyString,
  NonNegInt,
  NonNegNumber,
  PositiveInt,
  PositiveNumber,
  Score,
  StageCodeSchema,
  followsOrder,
  isAscending,
} from "./primitives.ts";
import { SqueezeRulesSchema } from "./rules.ts";
import { SAMPLE_MIN_N, WindowStatsSchema } from "./sentinelStats.ts";

/**
 * squeeze 块（`squeeze-1.2`）。单位约定：*_pct 是百分数（1.5 = 1.5%），*_m 是百万美元，funding_pct 是单期费率百分数。
 * 1.1 与 1.2 新增的键都带默认值，旧版的快照仍能解析：空数组 / null 表示「旧快照不知道」。
 */

export const ExchangeCountsSchema = z.object({
  binance: NonNegInt,
  okx: NonNegInt,
});

export const RunInfoSchema = z.object({
  id: NonEmptyString,
  started_ms: EpochMs,
  finished_ms: EpochMs,
  duration_ms: NonNegInt,
  rule_version: z.string(),
  universe: ExchangeCountsSchema,
  deep_scanned: ExchangeCountsSchema,
  errors: z.array(z.string()),
});
export type RunInfo = z.infer<typeof RunInfoSchema>;

export const FACTOR_KEYS = ["f1", "f2", "f3", "f4", "f5", "f6"] as const;
export type FactorKey = (typeof FACTOR_KEYS)[number];

export const FactorScoresSchema = z.object({
  f1: NonNegInt,
  f2: NonNegInt,
  f3: NonNegInt,
  f4: NonNegInt,
  f5: NonNegInt,
  f6: NonNegInt,
});
export type FactorScores = z.infer<typeof FactorScoresSchema>;

/** 页面认识的触发项代码，顺序同契约包的 HitCode。 */
export const HIT_CODES = [
  "f1.no_spot",
  "f1.interval",
  "f2.ratio",
  "f3.doi",
  "f4.funding",
  "f4.basis",
  "f5.ls_div",
  "f5.glb_ls",
  "f6.max_3d",
  "f6.dd_7d",
] as const;
export type HitCode = (typeof HIT_CODES)[number];

/** 一个命中的触发项。代码不限于 HIT_CODES：规则先于页面升级时，不认识的代码不该让整块报错。 */
export const TriggerHitSchema = z.object({
  code: NonEmptyString,
  score: PositiveInt,
  /** 判定用的数值，单位随代码；没有数值含义时为 null。 */
  value: z.number().nullable(),
});
export type TriggerHit = z.infer<typeof TriggerHitSchema>;

export const SqueezeCandidateSchema = z.object({
  exchange: ExchangeSchema,
  sym: NonEmptyString,
  inst_id: NonEmptyString,
  price: PositiveNumber,
  chg_4h_pct: z.number().nullable(),
  chg_24h_pct: z.number(),
  vol_24h_m: NonNegNumber,
  oi_m: NonNegNumber.nullable(),
  oi_vol_ratio: NonNegNumber.nullable(),
  doi_24h_pct: z.number().nullable(),
  doi_48h_pct: z.number().nullable(),
  has_spot: z.boolean(),
  fr_int_h: PositiveInt.nullable(),
  funding_pct: z.number().nullable(),
  basis_pct: z.number().nullable(),
  top_ls: NonNegNumber.nullable(),
  glb_ls: NonNegNumber.nullable(),
  ls_div: NonNegNumber.nullable(),
  taker_bs: NonNegNumber.nullable(),
  dd_7d_pct: z.number().nullable(),
  max_3d_30d_pct: z.number().nullable(),
  squeeze_score: Score,
  factor_scores: FactorScoresSchema,
  stage_code: StageCodeSchema,
  stage_label: z.string(),
  triggers: z.array(z.string()),
  action_hint: z.string(),
  rule_version: z.string(),
  updated_ms: EpochMs,
  is_dual: z.boolean(),
  cross_tag: z.string().nullable(),
  cross_prio: CrossPrioSchema.nullable(),
  peer_score: Score.nullable(),
  peer_stage: StageCodeSchema.nullable(),
  trade_url: NonEmptyString,
  /** 命中的触发项（结构化，与 triggers 同源）；旧快照为空。 */
  trigger_hits: z.array(TriggerHitSchema).default([]),
  /** 进入当前阶段的时刻；旧快照或没有记录为 null。 */
  stage_entered_ms: EpochMs.nullable().default(null),
  /** 本轮有输入缺失的因子：缺一项就列，缺的那一项按 0 分计；空数组 = 都有，null = 旧快照不知道。 */
  missing_factors: z
    .array(z.enum(FACTOR_KEYS))
    .refine((v) => followsOrder(v, FACTOR_KEYS), "missing_factors 必须升序且不重复")
    .nullable()
    .default(null),
});
export type SqueezeCandidate = z.infer<typeof SqueezeCandidateSchema>;

export const CandidateBriefSchema = z.object({
  inst_id: NonEmptyString,
  price: PositiveNumber,
  chg_24h_pct: z.number(),
  vol_24h_m: NonNegNumber,
  oi_m: NonNegNumber.nullable(),
  funding_pct: z.number().nullable(),
  squeeze_score: Score,
  stage_code: StageCodeSchema,
  stage_label: z.string(),
  trade_url: NonEmptyString,
});
export type CandidateBrief = z.infer<typeof CandidateBriefSchema>;

export const DualRowSchema = z.object({
  sym: NonEmptyString,
  cross_tag: z.string(),
  cross_prio: CrossPrioSchema,
  binance: CandidateBriefSchema,
  okx: CandidateBriefSchema,
  funding_diff_pct: z.number().nullable(),
  /** 按倍数前缀换算后 (OKX ÷ 币安 − 1) × 100；旧快照为 null。 */
  price_diff_pct: z.number().nullable().default(null),
});
export type DualRow = z.infer<typeof DualRowSchema>;

/**
 * 代号相同、但价差超过阈值所以没有配对的标的。两种可能，这里分不出来，页面要都写上：
 * 同名不同币；或者是同一个币，但充提暂停等原因让两所价格脱节。
 */
export const UnpairedRowSchema = z.object({
  sym: NonEmptyString,
  binance: CandidateBriefSchema,
  okx: CandidateBriefSchema,
  /** 口径同 DualRow.price_diff_pct。 */
  price_diff_pct: z.number(),
});
export type UnpairedRow = z.infer<typeof UnpairedRowSchema>;

export const OutcomeSchema = z.object({
  ret_pct: z.number(),
  mfe_pct: z.number(),
  mae_pct: z.number(),
  filled_ms: EpochMs,
  /** 同一窗口 BTC 的收益、同所扫描范围内标的的等权收益；取不到或旧快照为 null，不是 0。 */
  btc_ret_pct: z.number().nullable().default(null),
  peers_ret_pct: z.number().nullable().default(null),
});
export type Outcome = z.infer<typeof OutcomeSchema>;

export const OUTCOME_WINDOWS = ["4h", "24h", "48h", "72h"] as const;
export type OutcomeWindow = (typeof OUTCOME_WINDOWS)[number];

/** null 表示还没到期、待回填，或已放弃回填（放弃的窗口列在 SignalRow.given_up_h）。 */
export const SignalOutcomesSchema = z.object({
  "4h": OutcomeSchema.nullable(),
  "24h": OutcomeSchema.nullable(),
  "48h": OutcomeSchema.nullable(),
  "72h": OutcomeSchema.nullable(),
});

export const SignalRowSchema = z.object({
  id: NonEmptyString,
  exchange: ExchangeSchema,
  sym: NonEmptyString,
  stage_code: StageCodeSchema,
  score: Score,
  price: PositiveNumber,
  triggered_ms: EpochMs,
  outcomes: SignalOutcomesSchema,
  /** 触发前所处的阶段；首次见到该合约或旧快照为 null。 */
  prev_stage_code: StageCodeSchema.nullable().default(null),
  /** 已放弃回填的窗口（小时）：对应的归因为 null，但不是「待回填」。 */
  given_up_h: z.array(PositiveInt).default([]),
});
export type SignalRow = z.infer<typeof SignalRowSchema>;

export const StageStatSchema = z.object({
  stage_code: StageCodeSchema,
  count: NonNegInt,
  win_rate_24h_pct: z.number().min(0).max(100).nullable(),
  avg_ret_24h_pct: z.number().nullable(),
  avg_mfe_24h_pct: z.number().nullable(),
  avg_mae_24h_pct: z.number().nullable(),
  sample_24h: NonNegInt,
});
export type StageStat = z.infer<typeof StageStatSchema>;

/** 一个窗口上，信号的平均收益比两种基准各多多少（百分点）。 */
export const StageEdgeSchema = z
  .object({
    window_h: PositiveInt,
    /** 两种基准都取到的样本数；两个差值都只在这些样本上算。 */
    n: NonNegInt,
    vs_btc_pct: z.number().nullable(),
    vs_peers_pct: z.number().nullable(),
  })
  .refine(
    (v) => v.n >= SAMPLE_MIN_N || (v.vs_btc_pct === null && v.vs_peers_pct === null),
    `n < ${SAMPLE_MIN_N} 时两个差值必须为 null`,
  );
export type StageEdge = z.infer<typeof StageEdgeSchema>;

/** 某阶段在一个周期里的事后表现（做多视角）；与基准的差在 edges 里，by_window 的 edge_pct 恒为 null。 */
export const StagePerfSchema = z
  .object({
    stage_code: StageCodeSchema,
    period_d: PositiveInt,
    rule_version: NonEmptyString,
    /** 信号总数，含还没到期、没回填上的。 */
    n: PositiveInt,
    /** 样本不足 30 的窗口只有样本数。 */
    by_window: z.array(WindowStatsSchema).min(1),
    /** 比 BTC、比同所多多少，窗口升序；旧快照为空。 */
    edges: z
      .array(StageEdgeSchema)
      .refine((v) => isAscending(v.map((edge) => edge.window_h)), "edges 的窗口必须升序且不重复")
      .default([]),
  })
  .refine(
    ({ by_window, edges }) => {
      const filled = new Map(by_window.map((cell) => [cell.window_h, cell.filled]));
      return edges.every((edge) => edge.n <= (filled.get(edge.window_h) ?? -1));
    },
    { error: "edges 的窗口必须在 by_window 里，且 n 不超过同窗口的 filled", path: ["edges"] },
  );
export type StagePerf = z.infer<typeof StagePerfSchema>;

/** 没配对的标的与已配对的、与规则里的阈值互相对得上。 */
function checkUnpaired(
  block: {
    readonly rules: { readonly dual: { readonly max_price_diff_pct: number | null } };
    readonly dual: readonly DualRow[];
    readonly unpaired: readonly UnpairedRow[];
  },
  ctx: z.RefinementCtx,
): void {
  const fail = (message: string): void => {
    ctx.addIssue({ code: "custom", message, path: ["unpaired"] });
  };
  const gaps = block.unpaired.map((row) => Math.abs(row.price_diff_pct));
  if (gaps.some((gap, i) => i > 0 && gap > (gaps[i - 1] as number))) fail("unpaired 必须按 |price_diff_pct| 降序");
  const paired = new Set(block.dual.map((row) => row.sym));
  if (block.unpaired.some((row) => paired.has(row.sym))) fail("unpaired 的 sym 不得同时出现在 dual 里");
  const limit = block.rules.dual.max_price_diff_pct;
  // 后端按原值判定、按舍入值发布：刚超过阈值的一行可能舍入成阈值本身，所以等于也放行。
  if (limit !== null && gaps.some((gap) => gap < limit)) fail("unpaired 每行的价差不能小于 max_price_diff_pct");
}

export const SqueezeBlockSchema = z
  .object({
    run: RunInfoSchema,
    rules: SqueezeRulesSchema,
    candidates: z.array(SqueezeCandidateSchema),
    dual: z.array(DualRowSchema),
    signals: z.array(SignalRowSchema),
    stage_stats: z.array(StageStatSchema),
    /** 阶段 × 周期 × 规则版本；旧快照为空。 */
    stage_perf: z.array(StagePerfSchema).default([]),
    /** 代号相同但价差过大、没有配对的标的，按 |price_diff_pct| 降序；旧快照为空。 */
    unpaired: z.array(UnpairedRowSchema).default([]),
  })
  .superRefine(checkUnpaired);
export type SqueezeBlock = z.infer<typeof SqueezeBlockSchema>;

import { z } from "zod";

import { EpochMs, NonEmptyString, NonNegInt, Pct100, PositiveInt, Share, isAscending } from "./primitives.ts";
import { SAMPLE_MIN_N } from "./sentinelStats.ts";

/**
 * score 块（`score-1.1`，cadence 3600s）：综合评分。与 packages/contract 的 score.py、score_evidence.py 一一对应。
 * 1.1 加了因子与评分版本的长历史检验、因子的预设方向、各版绑定的因子集、影子对照与补算的历史分数，
 * 都带默认值，1.0 的快照仍能解析。
 *
 * 展示纪律：score 为 null 时显示「数据不足」，绝不显示 0；disclosure.notes 的每一句都必须原样显示。
 */

export const SCORE_BANDS = ["strong_bear", "bear", "neutral", "bull", "strong_bull"] as const;
export const ScoreBandSchema = z.enum(SCORE_BANDS);
export type ScoreBand = z.infer<typeof ScoreBandSchema>;

/** experimental 实验评分；calibrated 回测定权且核对过留出集。 */
export const ScoreStatusSchema = z.enum(["experimental", "calibrated"]);
export type ScoreStatus = z.infer<typeof ScoreStatusSchema>;

/** 资金流 / 持仓与杠杆 / 期权 / 波动与量能 / 结构 / 外部。 */
export const FACTOR_FAMILIES = ["F", "P", "O", "V", "S", "E"] as const;
export type FactorFamily = (typeof FACTOR_FAMILIES)[number];

/** 核心层 / 卫星层 / 只观察不计分。 */
export const FACTOR_LAYERS = ["core", "satellite", "watch"] as const;
export type FactorLayer = (typeof FACTOR_LAYERS)[number];

/** 取不到值的原因。 */
export const FACTOR_REASONS = [
  "no_data",
  "low_coverage",
  "stale_input",
  "short_baseline",
  "zero_dispersion",
  "disabled",
  "not_connected",
] as const;
export type FactorReason = (typeof FACTOR_REASONS)[number];

export const MAX_SCORE_HISTORY = 180;
export const MAX_SCORE_REPLAYED = 180;
export const MAX_TOP_FACTORS = 5;

/** −100…100 的整数，正为偏多。 */
const SignedScore = z.int().min(-100).max(100);

/** 长历史检验的结论：与计分方向同向且显著 / 相反且显著 / 不显著 / 样本不足。 */
export const EVIDENCE_VERDICTS = ["supports", "opposite", "not_significant", "insufficient"] as const;
export const EvidenceVerdictSchema = z.enum(EVIDENCE_VERDICTS);
export type EvidenceVerdict = z.infer<typeof EvidenceVerdictSchema>;

/** 一个未来窗口上的检验结果；ic 按「标准化值与未来收益」算，方向是否相反看 verdict。 */
export const EvidenceWindowSchema = z
  .object({
    window_h: PositiveInt,
    ic: z.number().min(-1).max(1),
    t_adj: z.number(),
    n_eff: NonNegInt,
    /** 各折里与整体同号的折数。 */
    same_sign_folds: NonNegInt,
    folds: PositiveInt,
    /** 是否过了多重检验校正。 */
    passed_fdr: z.boolean(),
  })
  .refine((v) => v.same_sign_folds <= v.folds, "same_sign_folds 不能大于 folds");
export type EvidenceWindow = z.infer<typeof EvidenceWindowSchema>;

const EvidenceWindows = z
  .array(EvidenceWindowSchema)
  .refine((v) => isAscending(v.map((cell) => cell.window_h)), "windows 必须按窗口升序且不重复");

/** 一个因子在长历史上的检验结论。 */
export const FactorEvidenceSchema = z
  .object({ verdict: EvidenceVerdictSchema, windows: EvidenceWindows })
  .refine((v) => v.verdict === "insufficient" || v.windows.length > 0, "结论不是样本不足时至少一个窗口");
export type FactorEvidence = z.infer<typeof FactorEvidenceSchema>;

/** 一个评分版本在长历史上的检验结论；in_sample=true 表示权重就是在这段历史上定的，页面必须写明。 */
export const ScorerEvidenceSchema = z.object({
  from_ms: EpochMs,
  to_ms: EpochMs,
  run_id: NonEmptyString,
  data_hash: NonEmptyString,
  verdict: EvidenceVerdictSchema,
  windows: EvidenceWindows,
  in_sample: z.boolean(),
});
export type ScorerEvidence = z.infer<typeof ScorerEvidenceSchema>;

/** 并行期间一个版本的累计表现。 */
export const VersionTrackSchema = z
  .object({
    scorer_version: NonEmptyString,
    /** 并行期内的正式格数，含没有分数的。 */
    slots: NonNegInt,
    null_slots: NonNegInt,
    avg_coverage: Share.nullable(),
    band_changes: NonNegInt,
    /** 偏多、偏空各档里已回填 24 小时收益的格数。 */
    filled_24h: NonNegInt,
    /** 顺着分档方向的 24 小时平均收益，百分数；样本不足 30 为 null。 */
    aligned_ret_24h_pct: z.number().nullable(),
  })
  .refine((v) => v.null_slots <= v.slots, "null_slots 不能大于 slots")
  .refine(
    (v) => v.filled_24h >= SAMPLE_MIN_N || v.aligned_ret_24h_pct === null,
    `filled_24h < ${SAMPLE_MIN_N} 时 aligned_ret_24h_pct 必须为 null`,
  );
export type VersionTrack = z.infer<typeof VersionTrackSchema>;

/** 线上与影子两版的并行对照。 */
export const ShadowTrackSchema = z.object({
  since_ms: EpochMs,
  days: NonNegInt,
  days_need: PositiveInt,
  /** 两版分档相同的格数占比；没有可比的格为 null。 */
  agree_pct: Pct100.nullable(),
  /** 依次为线上、影子。 */
  rows: z.tuple([VersionTrackSchema, VersionTrackSchema]),
});
export type ShadowTrack = z.infer<typeof ShadowTrackSchema>;

export const TopFactorSchema = z.object({
  factor_id: NonEmptyString,
  label: NonEmptyString,
  /** 得分，范围 ±该因子的权重。 */
  points: z.number(),
});
export type TopFactor = z.infer<typeof TopFactorSchema>;

export const ScoreConflictSchema = z.object({
  active: z.boolean(),
  /** active=false 时为 null。 */
  reason: z.string().nullable(),
});
export type ScoreConflict = z.infer<typeof ScoreConflictSchema>;

export const TrainedSpanSchema = z.object({
  from_ms: EpochMs,
  to_ms: EpochMs,
  run_id: NonEmptyString,
});
export type TrainedSpan = z.infer<typeof TrainedSpanSchema>;

/** 一个评分版本在正式格上的结果；线上与影子版本同一结构。 */
export const ScoreViewSchema = z.object({
  scorer_version: NonEmptyString,
  config_hash: z.string().regex(/^[0-9a-f]{12}$/),
  status: ScoreStatusSchema,
  score: SignedScore.nullable(),
  band: ScoreBandSchema.nullable(),
  band_label: NonEmptyString,
  /** 有数据的因子权重 ÷ 100。 */
  coverage: Share,
  core_coverage: Share,
  n_used: NonNegInt,
  n_total: NonNegInt,
  /** 按 |points| 降序。 */
  top: z.array(TopFactorSchema).max(MAX_TOP_FACTORS),
  conflict: ScoreConflictSchema,
  /** 先验等权版为 null。 */
  trained: TrainedSpanSchema.nullable(),
  /** 长历史检验；没有做过、或旧快照为 null。 */
  evidence: ScorerEvidenceSchema.nullable().default(null),
  /** 这一版评分绑定的因子集；与块级那个（因子表用的）可以不同；旧快照为 null。 */
  factor_set_version: NonEmptyString.nullable().default(null),
});
export type ScoreView = z.infer<typeof ScoreViewSchema>;

/** 非正式整点的预览读数，不进任何统计。 */
export const ScorePreviewSchema = z.object({
  as_of_ms: EpochMs,
  score: SignedScore.nullable(),
  band: ScoreBandSchema.nullable(),
  coverage: Share,
});
export type ScorePreview = z.infer<typeof ScorePreviewSchema>;

/** 历史曲线上的一点；分数为 null 的格不下发，曲线留缺口。 */
export const ScorePointSchema = z.object({
  ts_ms: EpochMs,
  score: SignedScore,
  band: ScoreBandSchema,
});
export type ScorePoint = z.infer<typeof ScorePointSchema>;

export const ScoreRangeSchema = z.object({
  min: SignedScore,
  max: SignedScore,
  p10: z.number(),
  p90: z.number(),
});
export type ScoreRange = z.infer<typeof ScoreRangeSchema>;

export const FactorRowSchema = z.object({
  id: NonEmptyString,
  family: z.enum(FACTOR_FAMILIES),
  label: NonEmptyString,
  layer: z.enum(FACTOR_LAYERS),
  /** A 可回补 ≥ 2 年；B 30–240 天或代理口径；C 只能从记录之日起积累。 */
  history_class: z.enum(["A", "B", "C"]),
  /** proxy = 历史口径与线上不同。 */
  parity: z.enum(["same", "proxy"]),
  raw: z.number().nullable(),
  raw_unit: NonEmptyString,
  /** 标准化到 [-1, 1]。 */
  norm: z.number().min(-1).max(1).nullable(),
  /** 类别取值；数值因子为 null。 */
  cat: z.string().nullable(),
  coverage: Share.nullable(),
  /** 缺 raw 或 norm（类别因子缺 cat）时必有；short_baseline 显示「积累中」。 */
  reason: z.enum(FACTOR_REASONS).nullable(),
  as_of_ms: EpochMs.nullable(),
  /** 0 表示只观察不计分。 */
  weight: z.int().min(0).max(100),
  sign: z.literal([1, -1, 0]),
  /** 不计分、缺数据或数据许可未清时为 null，不是 0。 */
  points: z.number().nullable(),
  baseline_n: NonNegInt,
  /** 基线里来自长历史回灌的占比。 */
  seed_share: Share,
  /** 长历史检验；没有做过、或旧快照为 null。 */
  evidence: FactorEvidenceSchema.nullable().default(null),
  /** 因子集登记的预设方向，0 = 没有预设方向；与计分方向 `sign` 可以不同；旧快照为 null。 */
  prior_sign: z.literal([1, -1, 0]).nullable().default(null),
});
export type FactorRow = z.infer<typeof FactorRowSchema>;

export const DisclosureSchema = z.object({
  /** 权重所依据的样本；先验等权版为 null。 */
  sample: z.object({ span_days: NonNegInt, n_bars: NonNegInt, n_eff: NonNegInt }).nullable(),
  /** 留出集上的秩相关；没有为 null。 */
  ic: z
    .object({
      window_h: PositiveInt,
      value: z.number().min(-1).max(1),
      t_adj: z.number(),
      n_eff: NonNegInt,
    })
    .nullable(),
  hypotheses_tested: NonNegInt.nullable(),
  holdout_checked: z.boolean(),
  live_since_ms: EpochMs,
  live_days: NonNegInt,
  /** 固定披露句，逐句原样显示。 */
  notes: z.array(NonEmptyString).min(1),
});
export type Disclosure = z.infer<typeof DisclosureSchema>;

/** 影子对照的两行依次是线上与影子版本；没有影子版本就没有对照。 */
function tracksBothVersions(block: {
  readonly live: ScoreView;
  readonly shadow: ScoreView | null;
  readonly shadow_track: ShadowTrack | null;
}): boolean {
  if (block.shadow_track === null) return true;
  const [live, shadow] = block.shadow_track.rows;
  return live.scorer_version === block.live.scorer_version && shadow.scorer_version === block.shadow?.scorer_version;
}

export const ScoreBlockSchema = z
  .object({
    symbol: NonEmptyString,
    /** live / shadow / factors 对应的正式格时刻。 */
    as_of_ms: EpochMs,
    factor_set_version: NonEmptyString,
    live: ScoreViewSchema,
    shadow: ScoreViewSchema.nullable(),
    /** 最近整点正好是正式格、或那个整点的面板还没算好时为 null。 */
    preview: ScorePreviewSchema.nullable(),
    /** 近 30 日正式值，按 ts_ms 升序。 */
    history: z.array(ScorePointSchema).max(MAX_SCORE_HISTORY),
    range_30d: ScoreRangeSchema.nullable(),
    /** 因子集全部因子，顺序同规则文件。 */
    factors: z.array(FactorRowSchema),
    disclosure: DisclosureSchema,
    /** 线上与影子的并行对照；没有影子版本、或旧快照为 null。 */
    shadow_track: ShadowTrackSchema.nullable().default(null),
    /** 事后补算的历史分数，按 ts_ms 升序，与 history 没有相同的格；旧快照为空。 */
    replayed: z
      .array(ScorePointSchema)
      .max(MAX_SCORE_REPLAYED)
      .refine((v) => isAscending(v.map((point) => point.ts_ms)), "replayed 必须按 ts_ms 严格升序")
      .default([]),
  })
  .refine(tracksBothVersions, {
    error: "shadow_track.rows 必须依次为线上、影子两个版本",
    path: ["shadow_track"],
  })
  .refine(
    (v) => {
      const live = new Set(v.history.map((point) => point.ts_ms));
      return !v.replayed.some((point) => live.has(point.ts_ms));
    },
    { error: "replayed 与 history 不能重叠", path: ["replayed"] },
  );
export type ScoreBlock = z.infer<typeof ScoreBlockSchema>;

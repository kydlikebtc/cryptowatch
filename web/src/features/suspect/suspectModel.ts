import type { PivotKind, SampleTag, SuspectCombos, SuspectFeature, SuspectModel, Suspected } from "../../contract/index.ts";
import { fmtDateTime, fmtInt, fmtRatio } from "../../lib/format.ts";
import { ACCUMULATING } from "../../lib/formatMarket.ts";
import { fmtInterval, fmtShare } from "../sentinel-stats/statsModel.ts";

/**
 * 疑似拐点四模型视图的展示逻辑，全部是纯函数。
 *
 * 展示纪律：精度必须和区间、样本数、对照的基准率、样本内外一起出现；样本不足时只有样本数；
 * 只说「过去怎样」；四个模型并行，只数触发了几个，不合成一个总概率。
 */

export const SIDE_TEXT: Readonly<Record<PivotKind, string>> = { high: "见顶", low: "见底" };
const EXTREME_TEXT: Readonly<Record<PivotKind, string>> = { high: "新高", low: "新低" };
const TAG_TEXT: Readonly<Record<SampleTag, string>> = {
  insufficient: " · 样本不足，不给精度",
  low_confidence: " · 低置信",
  ok: "",
};
const MINUS = "−";

export interface Overview {
  readonly fired: number;
  readonly total: number;
  readonly kind: PivotKind | null;
  readonly text: string;
  readonly side: string;
}

/** 整块只讲一个方向（服务端保证四个模型的 kind 一致）；门槛不成立为 null。 */
function currentKind(suspected: Suspected): PivotKind | null {
  return suspected.models.find((model) => model.kind !== null)?.kind ?? null;
}

function sideText(kind: PivotKind | null, fired: number): string {
  if (kind === null) return "这根 4H K 线没有创阶段新高或新低，模型不评估";
  if (fired === 0) return `创了阶段${EXTREME_TEXT[kind]}，正在看是否${SIDE_TEXT[kind]}`;
  return `疑似${SIDE_TEXT[kind]}`;
}

/** 这个模型有几个条件拿不到数据。 */
function lostCount(model: SuspectModel): number {
  return model.features.filter((feature) => feature.hit === null).length;
}

/** 评估了，但一个条件都没有数据：得分 0 不代表「条件都不成立」。 */
function blind(model: SuspectModel): boolean {
  return model.kind !== null && lostCount(model) === model.features.length;
}

export function overview(suspected: Suspected): Overview {
  const fired = suspected.models.filter((model) => model.fired).length;
  const total = suspected.models.length;
  const kind = currentKind(suspected);
  const lost = suspected.models.filter(blind).length;
  return {
    fired,
    total,
    kind,
    text: kind === null ? "未评估" : `${fired} / ${total} 个模型触发`,
    side: `${sideText(kind, fired)}${lost === 0 ? "" : `；${lost} 个模型没有数据，没有参与判断`}`,
  };
}

export interface ScoreView {
  readonly score: string;
  readonly threshold: string;
  /** 得分要打折看的原因；没有为 null。 */
  readonly note: string | null;
}

/** 得分一行。契约里得分恒为数字：没评估、没有数据时那个 0 不是读数，不能照着写。 */
export function scoreView(model: SuspectModel): ScoreView {
  const threshold = String(model.threshold);
  if (model.kind === null) return { score: "未评估", threshold, note: null };
  if (blind(model)) return { score: "数据不可用", threshold, note: null };
  const lost = lostCount(model);
  const note = lost === 0 ? null : `${lost} 个条件无数据，按 0 分计，得分偏低`;
  return { score: String(model.score), threshold, note };
}

/** 历史精度一行：取整到 1%，样本量撑不起小数。 */
export function historyText(model: SuspectModel): string {
  const tail = `n=${model.n}${TAG_TEXT[model.sample_tag]}`;
  if (model.precision_pct === null) return `历史 ${tail}`;
  const interval = fmtInterval(model.ci_low_pct, model.ci_high_pct);
  return `历史精度 ${fmtShare(model.precision_pct)}（区间 ${interval}）· ${tail}`;
}

/** 与样本行基准率的对照；不如基准时直说。 */
export function compareText(model: SuspectModel, baseRowsPct: number | null): string {
  if (baseRowsPct === null) return `基准率${ACCUMULATING}`;
  const base = `对照基准率 ${fmtShare(baseRowsPct)}`;
  if (model.lift === null) return base;
  return `${base} · 提升 ${fmtRatio(model.lift)} 倍${model.lift < 1 ? "（不如基准）" : ""}`;
}

export interface LabeledText {
  readonly label: string;
  readonly text: string;
}

/** 两个基准率：分母与方向都不同，标签里写清楚。没有当前方向时服务端给的是两个方向合起来的占比。 */
export function baseRates(suspected: Suspected): readonly LabeledText[] {
  const kind = currentKind(suspected);
  const share = (value: number | null): string => (value === null ? ACCUMULATING : fmtShare(value));
  const [all, rows] =
    kind === null
      ? ["全部 4H K 线（见顶、见底各算一次的平均占比）", "已创新高或新低的 K 线（各看自己方向的占比）"]
      : [`全部 4H K 线里的${SIDE_TEXT[kind]}占比`, `已创${EXTREME_TEXT[kind]}的 K 线里的${SIDE_TEXT[kind]}占比`];
  return [
    { label: all, text: share(suspected.base_rate_all_pct) },
    { label: rows, text: share(suspected.base_rate_rows_pct) },
  ];
}

function signed(value: number, digits: number): string {
  const body = Math.abs(value).toFixed(digits);
  if (Number(body) === 0) return body;
  return `${value < 0 ? MINUS : "+"}${body}`;
}

const times = (value: number): string => `${fmtRatio(value)} 倍`;
const zScore = (value: number): string => `z ${signed(value, 2)}`;
const pctile = (value: number): string => `分位 ${value.toFixed(0)}`;

function divergence(value: number): string {
  if (value === 0) return "没有背离";
  return value < 0 ? "看跌背离" : "看涨背离";
}

/** 各条件读数的单位（与 `quant.pivots.conditions` 的模块说明一致）。 */
const VALUE_TEXT: Readonly<Record<string, (value: number) => string>> = {
  X2: times,
  X3: times,
  X4: (value) => `${signed(value, 1)} BTC`,
  X5: divergence,
  X6: zScore,
  X7: pctile,
  X8: pctile,
  X9: zScore,
  X10: (value) => `${fmtRatio(value)} × ATR`,
  X11: zScore,
  X12: times,
};

/** 条件的读数；服务端加了新条件时退回裸数字。 */
export function featureValue(feature: SuspectFeature): string {
  if (feature.value === null) return "";
  return (VALUE_TEXT[feature.id] ?? fmtRatio)(feature.value);
}

export interface FeatureView {
  readonly state: "hit" | "miss" | "na";
  /** 不靠颜色也能区分的记号。 */
  readonly mark: string;
  readonly text: string;
  readonly status: string;
}

/** 一个条件：成立 / 不成立 / 数据不可用 / 未评估（门槛不成立时根本没看它）。 */
export function featureText(feature: SuspectFeature, kind: PivotKind | null): FeatureView {
  const text = `${feature.label} ${featureValue(feature)}`.trim();
  if (feature.hit === null) {
    return { state: "na", mark: "?", text, status: kind === null ? "未评估" : "数据不可用" };
  }
  return feature.hit
    ? { state: "hit", mark: "✓", text, status: "成立" }
    : { state: "miss", mark: "·", text, status: "不成立" };
}

/** 组合库摘要的三小段。 */
export function combosText(combos: SuspectCombos): readonly string[] {
  const estimated =
    combos.reestimated_ms === null
      ? "还没有重估过"
      : `重估于 ${fmtDateTime(combos.reestimated_ms)}，下次 ${fmtDateTime(combos.next_ms)}`;
  return [
    `已激活 ${fmtInt(combos.active)} / ${fmtInt(combos.total)} 个组合`,
    `样本行已决 ${fmtInt(combos.rows_done)} / ${fmtInt(combos.rows_total)}`,
    estimated,
  ];
}

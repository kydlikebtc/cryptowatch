import type {
  EvidenceVerdict,
  EvidenceWindow,
  FactorRow,
  ScoreBlock,
  ScorerEvidence,
  ShadowTrack,
  VersionTrack,
} from "../../contract/index.ts";
import { SAMPLE_MIN_N } from "../../contract/index.ts";
import { DASH, fmtDate, fmtInt, fmtPct, toneOf } from "../../lib/format.ts";
import type { Tone } from "../../lib/format.ts";
import { fmtSigned } from "../../lib/formatMarket.ts";

/**
 * 长历史检验与影子对照的展示：全部是纯函数，只把块里的结论写成文字，不重新判断显著与否。
 *
 * 展示纪律：方向相反、不显著都要写出来，不只靠颜色；没检验过与旧快照没带这项数据是两回事，分开写；
 * 权重就是在这段历史上定的（样本内），必须当场说明。
 */

/** 评分瞄准的窗口（小时）：一个窗口都不显著时看它。 */
const TARGET_H = 24;

const VERDICT_TEXT: Readonly<Record<EvidenceVerdict, string>> = {
  supports: "支持",
  opposite: "方向相反",
  not_significant: "不显著",
  insufficient: "样本不足",
};
/** 版本状态里用的说法：「支持」单独出现时看不出支持什么。 */
const STATUS_TEXT: Readonly<Record<EvidenceVerdict, string>> = { ...VERDICT_TEXT, supports: "显著同向", opposite: "显著反向" };

/** 下结论的那个窗口：过了多重检验校正的里面 t 值最大的；都没过就看 24 小时，没有 24 小时看最长的。 */
export function keyWindow(windows: readonly EvidenceWindow[]): EvidenceWindow | null {
  const passed = windows.filter((w) => w.passed_fdr);
  if (passed.length > 0) return passed.reduce((best, w) => (Math.abs(w.t_adj) > Math.abs(best.t_adj) ? w : best));
  return windows.find((w) => w.window_h === TARGET_H) ?? windows.at(-1) ?? null;
}

/** t 值：负号与别处一致，正数不带加号。 */
function tText(t: number): string {
  return fmtSigned(t, 2).replace(/^\+/, "");
}

function foldsText(w: EvidenceWindow): string {
  return `${w.same_sign_folds}/${w.folds} 折同号`;
}

function windowText(w: EvidenceWindow): string {
  const passed = w.passed_fdr ? "，过了多重检验校正" : "";
  return `${w.window_h} 小时 IC ${fmtSigned(w.ic, 3)}（t ${tText(w.t_adj)}，有效样本 ${fmtInt(w.n_eff)}，${foldsText(w)}${passed}）`;
}

export interface EvidenceCell {
  readonly text: string;
  /** 第二行小字：下结论的窗口与数字；没有为 null。 */
  readonly sub: string | null;
  /** 全部窗口的数字，或为什么没有。 */
  readonly title: string;
}

/** 这份快照带没带检验结论：1.0 的旧快照整块都没有。 */
export function hasEvidence(block: ScoreBlock): boolean {
  return block.live.evidence !== null || block.factors.some((row) => row.evidence !== null);
}

/**
 * 因子表里「长历史检验」的一格。
 *
 * @param tested 这份快照带有检验结论；没带时写「未知」，不冒充「未检验」。
 */
export function factorEvidence(row: FactorRow, tested: boolean): EvidenceCell {
  const { evidence } = row;
  if (evidence === null) {
    return tested
      ? { text: "未检验", sub: null, title: "长历史检验里没有这个因子" }
      : { text: "未知", sub: null, title: "这份快照没有带检验结论" };
  }
  const key = keyWindow(evidence.windows);
  const title = evidence.windows.map(windowText).join("；");
  if (evidence.verdict === "insufficient") {
    const sub = key === null ? null : `有效样本 ${fmtInt(key.n_eff)}`;
    return { text: VERDICT_TEXT.insufficient, sub, title: title === "" ? "历史太短，下不了结论" : title };
  }
  const numbers = key === null ? [] : [`${key.window_h}h IC ${fmtSigned(key.ic, 3)}`, foldsText(key)];
  // 显著，但规则文件没有给它预设方向：谈不上「支持」哪个方向。计分方向由回测定的版本里，这样的因子也有
  // 非零的 sign，所以看预设方向；旧快照没带预设方向，退回看 sign。
  const loose = evidence.verdict === "supports" && (row.prior_sign ?? row.sign) === 0;
  return {
    text: loose ? "有关联" : VERDICT_TEXT[evidence.verdict],
    sub: [...(loose ? ["没有预设方向"] : []), ...numbers].join(" · "),
    title,
  };
}

/** 版本状态里的一段；旧快照没有结论时写未知，不说「没有检验过」。 */
export function evidenceStatus(evidence: ScorerEvidence | null): string {
  return `长历史检验${evidence === null ? "未知" : STATUS_TEXT[evidence.verdict]}`;
}

function spanText(evidence: ScorerEvidence): string {
  return `${fmtDate(evidence.from_ms, "UTC")} 至 ${fmtDate(evidence.to_ms, "UTC")}`;
}

/** 一版评分的检验结果，写成一句话。 */
export function scorerEvidenceText(evidence: ScorerEvidence | null): string {
  if (evidence === null) return "没有检验结论";
  const key = keyWindow(evidence.windows);
  const numbers = key === null ? "" : `，${windowText(key)}`;
  const biased = evidence.in_sample ? "。样本内：权重就是在这段历史上定的，数字偏乐观，不能当作证明" : "";
  return `${STATUS_TEXT[evidence.verdict]}${numbers}；历史取 ${spanText(evidence)}${biased}`;
}

/** 因子表上方的图例。 */
export function evidenceLegend(block: ScoreBlock): string {
  const { evidence } = block.live;
  const span = evidence === null ? "一段长历史" : ` ${spanText(evidence)} 的历史`;
  return [
    `「长历史检验」用${span}，看因子的标准化值与之后收益的秩相关（IC）。`,
    "支持：显著，且与预设方向一致；有关联：显著，但这个因子没有预设方向；方向相反：显著，但与预设方向相反；未检验：检验里没有这个因子。",
    "小字是下结论的那个窗口，「折同号」指把历史切成几段、其中几段与整体同号。",
  ].join("");
}

// ---------------------------------------------------------------- 影子对照
/** 「并行第 N 天 / 60 天」：开始并行的那天是第 1 天。 */
export function parallelText({ days, days_need: need }: ShadowTrack): string {
  return days >= need ? `并行已满 ${need} 天（共 ${days} 天）` : `并行第 ${days + 1} 天 / ${need} 天`;
}

export interface TrackCell {
  readonly text: string;
  readonly tone: Tone;
}

export interface TrackLine {
  readonly label: string;
  /** 依次为线上、影子。 */
  readonly cells: readonly [TrackCell, TrackCell];
}

const plain = (text: string): TrackCell => ({ text, tone: text === DASH ? "na" : "flat" });

function alignedCell(row: VersionTrack): TrackCell {
  const value = row.aligned_ret_24h_pct;
  if (value !== null) return { text: fmtPct(value), tone: toneOf(value) };
  return row.filled_24h < SAMPLE_MIN_N ? { text: `样本不足 ${SAMPLE_MIN_N}`, tone: "na" } : plain(DASH);
}

const TRACK: readonly (readonly [string, (row: VersionTrack) => TrackCell])[] = [
  ["正式格", (row) => plain(fmtInt(row.slots))],
  ["其中没有分数", (row) => plain(fmtInt(row.null_slots))],
  ["平均覆盖率", (row) => plain(row.avg_coverage === null ? DASH : fmtPct(row.avg_coverage * 100, { digits: 0, signed: false }))],
  ["分档变化", (row) => plain(`${fmtInt(row.band_changes)} 次`)],
  ["有方向且满 24 小时", (row) => plain(`${fmtInt(row.filled_24h)} 格`)],
  ["顺向 24 小时平均收益", alignedCell],
];

/** 对照表：每行一个指标，线上与影子并排。 */
export function trackLines(track: ShadowTrack): readonly TrackLine[] {
  const [live, shadow] = track.rows;
  return TRACK.map(([label, render]) => ({ label, cells: [render(live), render(shadow)] }));
}

/** 留一位小数：360 格里只差一格也要看得出来，取整会写成 100%。 */
export function agreeText(track: ShadowTrack): string {
  if (track.agree_pct === null) return "还没有两版都给出分数的格。";
  return `两版分档相同的格占 ${fmtPct(track.agree_pct, { digits: 1, signed: false })}。`;
}

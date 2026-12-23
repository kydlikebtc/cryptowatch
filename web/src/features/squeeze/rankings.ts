import type { SqueezeCandidate } from "../../contract/index.ts";

/** 48h OI 暴增榜：只看正增长，按增幅降序。 */
export function topOiSurge(
  candidates: readonly SqueezeCandidate[],
  limit: number,
): readonly SqueezeCandidate[] {
  return candidates
    .filter((c) => c.doi_48h_pct !== null && c.doi_48h_pct > 0)
    .map((candidate, index) => ({ candidate, index }))
    .sort(
      (a, b) =>
        (b.candidate.doi_48h_pct ?? 0) - (a.candidate.doi_48h_pct ?? 0) || a.index - b.index,
    )
    .slice(0, limit)
    .map(({ candidate }) => candidate);
}

export interface PowderKegOptions {
  readonly limit: number;
  /** 入榜最低分，取服务端下发的 rules.list_min_score。 */
  readonly minScore: number;
}

/** 逼空火药桶：负费率 + 高分。按总分降序，同分时费率更负者优先。 */
export function topPowderKegs(
  candidates: readonly SqueezeCandidate[],
  options: PowderKegOptions,
): readonly SqueezeCandidate[] {
  return candidates
    .filter(
      (c) => c.funding_pct !== null && c.funding_pct < 0 && c.squeeze_score >= options.minScore,
    )
    .map((candidate, index) => ({ candidate, index }))
    .sort(
      (a, b) =>
        b.candidate.squeeze_score - a.candidate.squeeze_score ||
        (a.candidate.funding_pct ?? 0) - (b.candidate.funding_pct ?? 0) ||
        a.index - b.index,
    )
    .slice(0, options.limit)
    .map(({ candidate }) => candidate);
}

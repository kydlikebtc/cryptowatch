import type { Exchange, SqueezeCandidate, StageCode } from "../../contract/index.ts";

export interface CandidateFilter {
  readonly exchange: "all" | Exchange;
  /** 空数组表示不限阶段。 */
  readonly stages: readonly StageCode[];
  readonly noSpotOnly: boolean;
  readonly minScore: number;
  readonly query: string;
}

export const DEFAULT_FILTER: CandidateFilter = {
  exchange: "all",
  stages: [],
  noSpotOnly: false,
  minScore: 0,
  query: "",
};

export function isFilterActive(filter: CandidateFilter): boolean {
  return (
    filter.exchange !== "all" ||
    filter.stages.length > 0 ||
    filter.noSpotOnly ||
    filter.minScore > 0 ||
    filter.query.trim() !== ""
  );
}

function matches(candidate: SqueezeCandidate, filter: CandidateFilter, query: string): boolean {
  if (filter.exchange !== "all" && candidate.exchange !== filter.exchange) return false;
  if (filter.stages.length > 0 && !filter.stages.includes(candidate.stage_code)) return false;
  if (filter.noSpotOnly && candidate.has_spot) return false;
  if (candidate.squeeze_score < filter.minScore) return false;
  if (query !== "" && !candidate.sym.toUpperCase().includes(query)) return false;
  return true;
}

export function filterCandidates(
  candidates: readonly SqueezeCandidate[],
  filter: CandidateFilter,
): readonly SqueezeCandidate[] {
  const query = filter.query.trim().toUpperCase();
  return candidates.filter((candidate) => matches(candidate, filter, query));
}

/** 切换某个阶段的选中状态，返回新的筛选条件。 */
export function toggleStage(filter: CandidateFilter, stage: StageCode): CandidateFilter {
  const stages = filter.stages.includes(stage)
    ? filter.stages.filter((s) => s !== stage)
    : [...filter.stages, stage];
  return { ...filter, stages };
}

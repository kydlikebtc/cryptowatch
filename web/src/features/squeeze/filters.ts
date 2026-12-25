import type { Exchange, SqueezeCandidate, StageCode } from "../../contract/index.ts";

export interface CandidateFilter {
  readonly exchange: "all" | Exchange;
  /** 空数组表示不限阶段。 */
  readonly stages: readonly StageCode[];
  readonly noSpotOnly: boolean;
  readonly minScore: number;
  /** 只看命中了这一项的标的（触发代码）；null 表示不限。不限于页面认识的代码。 */
  readonly hit: string | null;
  readonly query: string;
}

export const DEFAULT_FILTER: CandidateFilter = {
  exchange: "all",
  stages: [],
  noSpotOnly: false,
  minScore: 0,
  hit: null,
  query: "",
};

/**
 * 这批候选带没带结构化的命中条件。总分是各项命中之和，有分却没有命中项的是旧快照：
 * 按命中条件筛会把全部标的都筛掉，看上去像「一个都没命中」。
 */
export function knowsHits(candidates: readonly SqueezeCandidate[]): boolean {
  return candidates.every((c) => c.squeeze_score === 0 || c.trigger_hits.length > 0);
}

/** 去掉命中条件这一项（旧快照用不上），其余照旧。 */
export function withoutHit(filter: CandidateFilter): CandidateFilter {
  return { ...filter, hit: null };
}

export function isFilterActive(filter: CandidateFilter): boolean {
  return (
    filter.exchange !== "all" ||
    filter.stages.length > 0 ||
    filter.noSpotOnly ||
    filter.minScore > 0 ||
    filter.hit !== null ||
    filter.query.trim() !== ""
  );
}

/** 交易所合约标识里计价币之后的部分：RAYSOLUSDT、LUNA-USDT-SWAP。 */
const QUOTE_SUFFIX = /[-_]?USDT(?:-SWAP)?$/;

/** 搜代号，也搜合约本来的名字：改过名的合约（RAYSOL 现在叫 RAY），新旧两个名字都要找得到。 */
function matchesQuery({ sym, inst_id: instId }: SqueezeCandidate, query: string): boolean {
  const base = instId.toUpperCase().replace(QUOTE_SUFFIX, "");
  const wanted = query.replace(QUOTE_SUFFIX, "") || query;
  return sym.toUpperCase().includes(wanted) || base.includes(wanted);
}

function matches(candidate: SqueezeCandidate, filter: CandidateFilter, query: string): boolean {
  if (filter.exchange !== "all" && candidate.exchange !== filter.exchange) return false;
  if (filter.stages.length > 0 && !filter.stages.includes(candidate.stage_code)) return false;
  if (filter.noSpotOnly && candidate.has_spot) return false;
  if (candidate.squeeze_score < filter.minScore) return false;
  if (filter.hit !== null && !candidate.trigger_hits.some((hit) => hit.code === filter.hit)) return false;
  if (query !== "" && !matchesQuery(candidate, query)) return false;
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

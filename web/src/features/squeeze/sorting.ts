import { STAGE_CODES } from "../../contract/index.ts";
import type { SqueezeCandidate } from "../../contract/index.ts";

export const SORT_KEYS = [
  "sym",
  "stage_code",
  "squeeze_score",
  "price",
  "chg_4h_pct",
  "chg_24h_pct",
  "vol_24h_m",
  "oi_m",
  "oi_vol_ratio",
  "doi_24h_pct",
  "doi_48h_pct",
  "funding_pct",
  "basis_pct",
  "ls_div",
  "taker_bs",
  "dd_7d_pct",
  "max_3d_30d_pct",
] as const satisfies readonly (keyof SqueezeCandidate)[];
export type SortKey = (typeof SORT_KEYS)[number];

export const SORT_DIRS = ["asc", "desc"] as const;
export type SortDir = (typeof SORT_DIRS)[number];

export interface SortState {
  readonly key: SortKey;
  readonly dir: SortDir;
}

export const DEFAULT_SORT: SortState = { key: "squeeze_score", dir: "desc" };

/** 第一次点这些列时用升序（越小越值得看，或是文本列）。 */
const ASC_FIRST: ReadonlySet<SortKey> = new Set<SortKey>([
  "sym",
  "stage_code",
  "funding_pct",
  "basis_pct",
  "oi_vol_ratio",
  "dd_7d_pct",
]);

export function nextSort(current: SortState, key: SortKey): SortState {
  if (current.key === key) return { key, dir: current.dir === "asc" ? "desc" : "asc" };
  return { key, dir: ASC_FIRST.has(key) ? "asc" : "desc" };
}

function sortValue(candidate: SqueezeCandidate, key: SortKey): number | string | null {
  if (key === "stage_code") return STAGE_CODES.indexOf(candidate.stage_code);
  return candidate[key];
}

function compare(a: number | string, b: number | string): number {
  if (typeof a === "string" || typeof b === "string") return String(a).localeCompare(String(b));
  return a - b;
}

/** 稳定排序；空值不论升降序都排在最后。 */
export function sortCandidates(
  candidates: readonly SqueezeCandidate[],
  sort: SortState,
): readonly SqueezeCandidate[] {
  const sign = sort.dir === "asc" ? 1 : -1;
  return candidates
    .map((candidate, index) => ({ candidate, index, value: sortValue(candidate, sort.key) }))
    .sort((a, b) => {
      if (a.value === null && b.value === null) return a.index - b.index;
      if (a.value === null) return 1;
      if (b.value === null) return -1;
      return sign * compare(a.value, b.value) || a.index - b.index;
    })
    .map(({ candidate }) => candidate);
}

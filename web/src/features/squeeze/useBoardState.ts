import { useEffect, useState } from "react";
import { z } from "zod";

import { usePersistedState } from "../../app/usePersistedState.ts";
import { ExchangeSchema, NonEmptyString, Score, StageCodeSchema } from "../../contract/index.ts";
import { createLogger } from "../../lib/logger.ts";
import { DEFAULT_FILTER, isFilterActive } from "./filters.ts";
import type { CandidateFilter } from "./filters.ts";
import { DEFAULT_SORT, SORT_DIRS, SORT_KEYS } from "./sorting.ts";
import type { SortState } from "./sorting.ts";

const log = createLogger("squeeze.board");

export const BOARD_FILTER_KEY = "cd.squeeze.filter.v1";
export const BOARD_SORT_KEY = "cd.squeeze.sort.v1";

/** 记住的筛选条件。搜索框不在内：那是临时查一个代码，记住了只会让下次打开时少掉几乎全部标的。 */
type SavedFilter = Omit<CandidateFilter, "query">;

const SAVED_FILTER: z.ZodType<SavedFilter> = z.object({
  exchange: z.union([z.literal("all"), ExchangeSchema]),
  stages: z.array(StageCodeSchema),
  noSpotOnly: z.boolean(),
  minScore: Score,
  hit: NonEmptyString.nullable(),
});
const SAVED_SORT: z.ZodType<SortState> = z.object({ key: z.enum(SORT_KEYS), dir: z.enum(SORT_DIRS) });

function split({ query, ...saved }: CandidateFilter): { readonly query: string; readonly saved: SavedFilter } {
  return { query, saved };
}
const NO_FILTER = split(DEFAULT_FILTER);

export interface BoardState {
  readonly filter: CandidateFilter;
  readonly setFilter: (filter: CandidateFilter) => void;
  readonly sort: SortState;
  readonly setSort: (change: (current: SortState) => SortState) => void;
}

/** 总榜的筛选与排序，存在本机，刷新或换页后还在。 */
export function useBoardState(): BoardState {
  const [saved, setSaved] = usePersistedState(BOARD_FILTER_KEY, SAVED_FILTER, NO_FILTER.saved);
  const [query, setQuery] = useState(NO_FILTER.query);
  const [sort, setSort] = usePersistedState(BOARD_SORT_KEY, SAVED_SORT, DEFAULT_SORT);
  const [restored] = useState(saved);
  useEffect(() => {
    // 标的「不见了」时先看这一条：多半是上次的筛选还开着。
    if (isFilterActive({ ...restored, query: "" })) log.info("board.filter_restored", { filter: restored });
  }, [restored]);
  return {
    filter: { ...saved, query },
    setFilter: (filter) => {
      const next = split(filter);
      setQuery(next.query);
      setSaved(next.saved);
    },
    sort,
    setSort,
  };
}

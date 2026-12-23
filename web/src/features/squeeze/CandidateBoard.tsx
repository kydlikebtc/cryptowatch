import { useMemo, useState } from "react";

import { Panel } from "../../components/Panel.tsx";
import { StateView } from "../../components/StateView.tsx";
import type { SqueezeBlock } from "../../contract/index.ts";
import { CandidateTable } from "./CandidateTable.tsx";
import { FilterBar } from "./FilterBar.tsx";
import { DEFAULT_FILTER, filterCandidates, isFilterActive } from "./filters.ts";
import type { CandidateFilter } from "./filters.ts";
import { DEFAULT_SORT, nextSort, sortCandidates } from "./sorting.ts";
import type { SortState } from "./sorting.ts";

/** 筛选总榜：筛选条 + 可排序表格。筛选与排序状态只存在于本组件。 */
export function CandidateBoard({ block }: { readonly block: SqueezeBlock }) {
  const [filter, setFilter] = useState<CandidateFilter>(DEFAULT_FILTER);
  const [sort, setSort] = useState<SortState>(DEFAULT_SORT);
  const rows = useMemo(
    () => sortCandidates(filterCandidates(block.candidates, filter), sort),
    [block.candidates, filter, sort],
  );
  const total = block.candidates.length;
  const reset = (
    <button
      type="button"
      className="btn"
      onClick={() => {
        setFilter(DEFAULT_FILTER);
      }}
    >
      清除筛选
    </button>
  );

  return (
    <Panel
      title="筛选总榜"
      className="panel--flush panel--board"
      meta={<span className="num">{`${rows.length} / ${total}`}</span>}
      actions={isFilterActive(filter) && rows.length > 0 ? reset : null}
    >
      <FilterBar
        filter={filter}
        onChange={setFilter}
        stages={block.rules.stages}
        scoreCap={block.rules.score_cap}
      />
      {total === 0 ? (
        <StateView kind="empty" title="本轮没有入围标的" detail="下一轮扫描完成后会自动更新。" />
      ) : rows.length === 0 ? (
        <StateView kind="empty" title="没有符合筛选条件的标的" detail="放宽条件或清除筛选后再看。" action={reset} />
      ) : (
        <CandidateTable
          rows={rows}
          rules={block.rules}
          sort={sort}
          onSort={(key) => {
            setSort((current) => nextSort(current, key));
          }}
        />
      )}
    </Panel>
  );
}

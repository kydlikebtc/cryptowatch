import { useEffect } from "react";

import { Panel } from "../../components/Panel.tsx";
import { StateView } from "../../components/StateView.tsx";
import type { SqueezeBlock } from "../../contract/index.ts";
import { createLogger } from "../../lib/logger.ts";
import { useReplaying } from "../replay/replayContext.ts";
import { CandidateTable } from "./CandidateTable.tsx";
import { FilterBar } from "./FilterBar.tsx";
import { DEFAULT_FILTER, filterCandidates, isFilterActive, knowsHits, withoutHit } from "./filters.ts";
import type { CandidateFilter } from "./filters.ts";
import { nextSort, sortCandidates } from "./sorting.ts";
import { useBoardState } from "./useBoardState.ts";

const log = createLogger("squeeze.board");

/** 数量；有标的被筛掉时一定写出来：筛选会记住，隔天打开容易忘了它还开着。 */
function CountMeta({ shown, total }: { readonly shown: number; readonly total: number }) {
  return (
    <>
      <span className="num">{`${shown} / ${total}`}</span>
      {shown < total ? <span>{` · 筛选隐藏了 ${total - shown} 个`}</span> : null}
    </>
  );
}

/** 旧快照没有命中条件时，存下的这一项先不生效（否则全部标的都会被筛掉）。 */
function useApplicableFilter(filter: CandidateFilter, hitsKnown: boolean): CandidateFilter {
  const ignored = !hitsKnown && filter.hit !== null ? filter.hit : null;
  useEffect(() => {
    if (ignored !== null) log.info("board.hit_filter_ignored", { hit: ignored });
  }, [ignored]);
  return ignored === null ? filter : withoutHit(filter);
}

/** 一个入围的都没有。回放的那个时刻不会再变，不说「会自动更新」。 */
function NoCandidates() {
  const replaying = useReplaying();
  return (
    <StateView
      kind="empty"
      title="本轮没有入围标的"
      detail={replaying ? null : "下一轮扫描完成后会自动更新。"}
    />
  );
}

/** 筛选总榜：筛选条 + 可排序表格。筛选与排序存在本机。 */
export function CandidateBoard({ block }: { readonly block: SqueezeBlock }) {
  const { filter, setFilter, sort, setSort } = useBoardState();
  const hitsKnown = knowsHits(block.candidates);
  const applied = useApplicableFilter(filter, hitsKnown);
  const rows = sortCandidates(filterCandidates(block.candidates, applied), sort);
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
      meta={<CountMeta shown={rows.length} total={total} />}
      actions={isFilterActive(applied) && rows.length > 0 ? reset : null}
      resetKey={block}
    >
      <FilterBar filter={filter} onChange={setFilter} block={block} hitsKnown={hitsKnown} />
      {total === 0 ? (
        <NoCandidates />
      ) : rows.length === 0 ? (
        <StateView kind="empty" title="没有符合筛选条件的标的" detail="放宽条件或清除筛选后再看。" action={reset} />
      ) : (
        <CandidateTable
          rows={rows}
          unpaired={block.unpaired}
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

import { Fragment, useState } from "react";

import { Chip, ExchangeTag } from "../../components/badges.tsx";
import { exchangeName } from "../../components/exchange.ts";
import { ExtLink } from "../../components/ExtLink.tsx";
import type { SqueezeCandidate, SqueezeRules, UnpairedRow } from "../../contract/index.ts";
import { CANDIDATE_COLUMNS } from "./candidateColumns.tsx";
import { CandidateDetail } from "./CandidateDetail.tsx";
import type { SortKey, SortState } from "./sorting.ts";

export interface CandidateTableProps {
  readonly rows: readonly SqueezeCandidate[];
  readonly unpaired: readonly UnpairedRow[];
  readonly rules: SqueezeRules;
  readonly sort: SortState;
  readonly onSort: (key: SortKey) => void;
}

const COL_COUNT = CANDIDATE_COLUMNS.length + 2;

function ariaSort(sort: SortState, key: SortKey): "ascending" | "descending" | "none" {
  if (sort.key !== key) return "none";
  return sort.dir === "asc" ? "ascending" : "descending";
}

interface SortHeaderProps {
  readonly sortKey: SortKey;
  readonly label: string;
  readonly hint: string;
  readonly align: "left" | "right";
  readonly sort: SortState;
  readonly onSort: (key: SortKey) => void;
  readonly sticky?: boolean;
}

function SortHeader({ sortKey, label, hint, align, sort, onSort, sticky = false }: SortHeaderProps) {
  const state = ariaSort(sort, sortKey);
  const arrow = state === "ascending" ? "↑" : state === "descending" ? "↓" : "";
  return (
    <th
      scope="col"
      aria-sort={state}
      className={`tbl__th tbl__th--${align}${sticky ? " tbl__sticky" : ""}`}
    >
      <button
        type="button"
        className="tbl__sort"
        title={hint}
        onClick={() => {
          onSort(sortKey);
        }}
      >
        {label}
        <span className="tbl__arrow" aria-hidden="true">
          {arrow}
        </span>
      </button>
    </th>
  );
}

function SymbolCell({ c }: { readonly c: SqueezeCandidate }) {
  return (
    <th scope="row" className="tbl__sticky symcell">
      <ExtLink href={c.trade_url} className="symcell__sym" title={`在 ${exchangeName(c.exchange)} 打开 ${c.inst_id}`}>
        {c.sym}
      </ExtLink>
      <ExchangeTag exchange={c.exchange} />
      {c.has_spot ? null : <Chip tone="accent">本所无现货</Chip>}
      {c.is_dual ? <Chip>双所</Chip> : null}
    </th>
  );
}

interface RowProps {
  readonly c: SqueezeCandidate;
  readonly rules: SqueezeRules;
  readonly open: boolean;
  readonly onToggle: () => void;
}

function CandidateRow({ c, rules, open, onToggle }: RowProps) {
  return (
    <tr className={`tbl__row tbl__row--${c.stage_code}`} data-testid="candidate-row">
      <SymbolCell c={c} />
      {CANDIDATE_COLUMNS.map((column) => (
        <td key={column.key} className={`tbl__td tbl__td--${column.align}`}>
          {column.render(c, rules)}
        </td>
      ))}
      <td className="tbl__td tbl__td--right">
        <button
          type="button"
          className="btn btn--ghost btn--mini"
          aria-expanded={open}
          aria-label={`${open ? "收起" : "展开"} ${c.sym} 详情`}
          onClick={onToggle}
        >
          {open ? "收起" : "详情"}
        </button>
      </td>
    </tr>
  );
}

/** 筛选总榜表格：列头排序、首列固定、行可展开。 */
export function CandidateTable({ rows, unpaired, rules, sort, onSort }: CandidateTableProps) {
  const [openId, setOpenId] = useState<string | null>(null);
  return (
    <div className="tblwrap">
      <table className="tbl">
        <thead>
          <tr>
            <SortHeader sortKey="sym" label="合约" hint="点击代码打开交易页" align="left" sort={sort} onSort={onSort} sticky />
            {CANDIDATE_COLUMNS.map((column) => (
              <SortHeader
                key={column.key}
                sortKey={column.key}
                label={column.label}
                hint={column.hint}
                align={column.align}
                sort={sort}
                onSort={onSort}
              />
            ))}
            <th scope="col" className="tbl__th tbl__th--right">
              <span className="sr-only">详情</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {rows.map((c) => {
            const id = `${c.exchange}:${c.inst_id}`;
            return (
              <Fragment key={id}>
                <CandidateRow
                  c={c}
                  rules={rules}
                  open={openId === id}
                  onToggle={() => {
                    setOpenId((current) => (current === id ? null : id));
                  }}
                />
                {openId === id ? (
                  <CandidateDetail candidate={c} rules={rules} unpaired={unpaired} colSpan={COL_COUNT} />
                ) : null}
              </Fragment>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

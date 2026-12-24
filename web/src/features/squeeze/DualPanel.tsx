import { CrossTag, StageBadge } from "../../components/badges.tsx";
import { ExtLink } from "../../components/ExtLink.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import { Panel } from "../../components/Panel.tsx";
import { StateView } from "../../components/StateView.tsx";
import type { CandidateBrief, DualRow, SqueezeBlock } from "../../contract/index.ts";
import { fmtFunding, fmtPct, fmtUsdM, toneOf } from "../../lib/format.ts";

function BriefCells({ brief }: { readonly brief: CandidateBrief }) {
  return (
    <>
      <td className="tbl__td tbl__td--left dual__first">
        <ExtLink href={brief.trade_url} className="dual__inst">
          {brief.inst_id}
        </ExtLink>
      </td>
      <td className="tbl__td tbl__td--left">
        <StageBadge code={brief.stage_code} label={brief.stage_label} compact />
      </td>
      <td className="tbl__td tbl__td--right">
        <Num>{brief.squeeze_score}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Pct value={brief.chg_24h_pct} digits={1} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Num tone={toneOf(brief.funding_pct)}>{fmtFunding(brief.funding_pct)}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Num tone={brief.oi_m === null ? "na" : "flat"}>{fmtUsdM(brief.oi_m)}</Num>
      </td>
    </>
  );
}

const BRIEF_HEADERS = ["合约", "阶段", "分", "24h", "费率", "OI"] as const;

function DualHead() {
  return (
        <thead>
          <tr>
            <th scope="col" rowSpan={2} className="tbl__th tbl__th--left tbl__sticky">
              标的
            </th>
            <th scope="col" rowSpan={2} className="tbl__th tbl__th--left">
              共振标签
            </th>
            <th scope="colgroup" colSpan={BRIEF_HEADERS.length} className="tbl__th tbl__th--group">
              币安
            </th>
            <th scope="colgroup" colSpan={BRIEF_HEADERS.length} className="tbl__th tbl__th--group">
              OKX
            </th>
            <th scope="col" rowSpan={2} className="tbl__th tbl__th--right" title="币安费率 − OKX 费率（百分点）">
              费率差
            </th>
          </tr>
          <tr>
            {(["binance", "okx"] as const).flatMap((exchange) =>
              BRIEF_HEADERS.map((header, index) => (
                <th
                  key={`${exchange}-${header}`}
                  scope="col"
                  className={`tbl__th tbl__th--${index < 2 ? "left" : "right"}${index === 0 ? " dual__first" : ""}`}
                >
                  {header}
                </th>
              )),
            )}
          </tr>
        </thead>
  );
}

function DualTable({ rows }: { readonly rows: readonly DualRow[] }) {
  return (
    <div className="tblwrap">
      <table className="tbl tbl--dual">
        <DualHead />
        <tbody>
          {rows.map((row) => (
            <tr key={row.sym} className="tbl__row" data-testid="dual-row">
              <th scope="row" className="tbl__sticky symcell">
                <span className="symcell__sym">{row.sym}</span>
              </th>
              <td className="tbl__td tbl__td--left">
                <CrossTag tag={row.cross_tag} prio={row.cross_prio} />
              </td>
              <BriefCells brief={row.binance} />
              <BriefCells brief={row.okx} />
              <td className="tbl__td tbl__td--right">
                <Num tone={toneOf(row.funding_diff_pct)}>{fmtPct(row.funding_diff_pct, { digits: 3 })}</Num>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

/** 双所比对：两所都入围的标的，按标签优先级排列。 */
export function DualPanel({ block }: { readonly block: SqueezeBlock }) {
  const sorted = block.dual
    .map((row, index) => ({ row, index }))
    .sort((a, b) => b.row.cross_prio - a.row.cross_prio || a.index - b.index)
    .map(({ row }) => row);
  return (
    <Panel
      title="双所比对"
      className="panel--flush"
      meta={<span className="num">{sorted.length} 个标的</span>}
      resetKey={block}
    >
      {sorted.length === 0 ? (
        <StateView kind="empty" title="本轮没有两所同时入围的标的" />
      ) : (
        <DualTable rows={sorted} />
      )}
    </Panel>
  );
}

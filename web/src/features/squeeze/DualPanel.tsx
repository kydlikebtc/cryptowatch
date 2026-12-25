import { CrossTag, StageBadge } from "../../components/badges.tsx";
import { ExtLink } from "../../components/ExtLink.tsx";
import { HintTh } from "../../components/HintTh.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import { Panel } from "../../components/Panel.tsx";
import { StateView } from "../../components/StateView.tsx";
import type { CandidateBrief, DualRow, Exchange, SqueezeBlock, SqueezeCandidate, UnpairedRow } from "../../contract/index.ts";
import { fmtFunding, fmtPct, fmtPrice, fmtUsdM, toneOf } from "../../lib/format.ts";
import { createLogger } from "../../lib/logger.ts";

const log = createLogger("squeeze.dual");

/** 某所某合约的结算周期（小时）；不知道为 null。 */
type IntervalOf = (exchange: Exchange, instId: string) => number | null;

/**
 * 比对行里没带结算周期，从候选里查；两所的合约名可能相同，按交易所加合约名认。
 * 周期只是附注：候选读不了时不标，比对表照常显示。
 */
function intervalLookup(candidates: readonly SqueezeCandidate[]): IntervalOf {
  try {
    const known = new Map(candidates.map((c) => [`${c.exchange}:${c.inst_id}`, c.fr_int_h]));
    return (exchange, instId) => known.get(`${exchange}:${instId}`) ?? null;
  } catch (error) {
    log.warn("dual.intervals_unreadable", { error });
    return () => null;
  }
}

function BriefCells({ brief, intervalH }: { readonly brief: CandidateBrief; readonly intervalH: number | null }) {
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
        {brief.funding_pct === null || intervalH === null ? null : <span className="unit">/{intervalH}h</span>}
      </td>
      <td className="tbl__td tbl__td--right">
        <Num tone={brief.oi_m === null ? "na" : "flat"}>{fmtUsdM(brief.oi_m)}</Num>
      </td>
    </>
  );
}

const BRIEF_HEADERS = ["合约", "阶段", "分", "24h", "费率", "OI"] as const;

/** 单期费率直接相减：周期不同（4h 对 2h）时差值不代表谁更贵。 */
const FUNDING_DIFF_HINT = "币安单期费率 − OKX 单期费率（百分点），两所结算周期不同时不能直接比";

/** 比价口径。 */
const PRICE_GAP_HINT = "按合约倍数换算后，OKX 价 ÷ 币安价 − 1";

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
            <HintTh scope="col" rowSpan={2} className="tbl__th tbl__th--right" hint={FUNDING_DIFF_HINT}>
              费率差
            </HintTh>
            <HintTh scope="col" rowSpan={2} className="tbl__th tbl__th--right" hint={PRICE_GAP_HINT}>
              价差
            </HintTh>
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

function DualTable({ rows, intervalOf }: { readonly rows: readonly DualRow[]; readonly intervalOf: IntervalOf }) {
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
              <BriefCells brief={row.binance} intervalH={intervalOf("binance", row.binance.inst_id)} />
              <BriefCells brief={row.okx} intervalH={intervalOf("okx", row.okx.inst_id)} />
              <td className="tbl__td tbl__td--right">
                <Num tone={toneOf(row.funding_diff_pct)}>{fmtPct(row.funding_diff_pct, { digits: 3 })}</Num>
              </td>
              <td className="tbl__td tbl__td--right">
                <Num tone={row.price_diff_pct === null ? "na" : "flat"}>{fmtPct(row.price_diff_pct)}</Num>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

const UNPAIRED_HEADERS = ["币安合约", "币安价", "OKX 合约", "OKX 价"] as const;

function QuoteCells({ brief }: { readonly brief: CandidateBrief }) {
  return (
    <>
      <td className="tbl__td tbl__td--left dual__first">
        <ExtLink href={brief.trade_url} className="dual__inst">
          {brief.inst_id}
        </ExtLink>
      </td>
      <td className="tbl__td tbl__td--right">
        <Num>{fmtPrice(brief.price)}</Num>
      </td>
    </>
  );
}

/** 代号相同但价格对不上的标的：点名、给出两边的价格与价差，并说明可能的原因。 */
function Unpaired({ rows, limitPct }: { readonly rows: readonly UnpairedRow[]; readonly limitPct: number | null }) {
  const gate = limitPct === null ? "过大" : `超过 ${limitPct}%`;
  return (
    <>
      <div className="tblwrap">
        <table className="tbl" aria-label="价差过大、没有配对">
          <thead>
            <tr>
              <th scope="col" className="tbl__th tbl__th--left tbl__sticky">
                未配对
              </th>
              {UNPAIRED_HEADERS.map((header, index) => (
                <th
                  key={header}
                  scope="col"
                  className={`tbl__th ${index % 2 === 0 ? "tbl__th--left dual__first" : "tbl__th--right"}`}
                >
                  {header}
                </th>
              ))}
              <HintTh scope="col" className="tbl__th tbl__th--right" hint={PRICE_GAP_HINT}>
                价差
              </HintTh>
            </tr>
          </thead>
          <tbody>
            {rows.map((row) => (
              <tr key={row.sym} className="tbl__row" data-testid="unpaired-row">
                <th scope="row" className="tbl__sticky symcell">
                  <span className="symcell__sym">{row.sym}</span>
                </th>
                <QuoteCells brief={row.binance} />
                <QuoteCells brief={row.okx} />
                <td className="tbl__td tbl__td--right">
                  <Num>{fmtPct(row.price_diff_pct)}</Num>
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="panel__note">
        {`代号相同，但两所价差${gate}，不当作同一个标的：不配对，也不给共振标签。可能不是同一个币，也可能是充提暂停等原因让两所价格脱节，先核对再看。`}
      </p>
    </>
  );
}

/** 双所比对：两所都上榜的标的，按标签优先级排列；价格对不上的另列。 */
export function DualPanel({ block }: { readonly block: SqueezeBlock }) {
  const { unpaired } = block;
  const sorted = block.dual
    .map((row, index) => ({ row, index }))
    .sort((a, b) => b.row.cross_prio - a.row.cross_prio || a.index - b.index)
    .map(({ row }) => row);
  return (
    <Panel
      title="双所比对"
      className="panel--flush"
      meta={
        <span className="num">
          {`${sorted.length} 个标的${unpaired.length > 0 ? `，另有 ${unpaired.length} 个未配对` : ""}`}
        </span>
      }
      resetKey={block}
    >
      {sorted.length === 0 ? (
        <StateView
          kind="empty"
          title={unpaired.length === 0 ? "本轮没有两所同时上榜的标的" : "本轮没有能配对的标的"}
        />
      ) : (
        <DualTable rows={sorted} intervalOf={intervalLookup(block.candidates)} />
      )}
      {unpaired.length === 0 ? null : <Unpaired rows={unpaired} limitPct={block.rules.dual.max_price_diff_pct} />}
    </Panel>
  );
}

import { HintTh } from "../../components/HintTh.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import type { FundingRow } from "../../contract/index.ts";
import { fmtFunding, toneOf } from "../../lib/format.ts";
import { ACCUMULATING, fmtSigned } from "../../lib/formatMarket.ts";
import { BlockPanel } from "./BlockPanel.tsx";
import { venueName } from "./venues.ts";

/** 费率的百分点变化：需要历史快照，不足时显示「积累中」。 */
function Delta({ value }: { readonly value: number | null }) {
  if (value === null) return <span className="tone-na">{ACCUMULATING}</span>;
  return <Num tone={toneOf(value)}>{fmtSigned(value, 4)}</Num>;
}

function StateTag({ row }: { readonly row: FundingRow }) {
  if (row.state_label === null || row.tone === null) return <span className="tone-na">{ACCUMULATING}</span>;
  return (
    <span className={`ftone ftone--${row.tone}`} title={row.state_code ?? undefined}>
      {row.state_label}
    </span>
  );
}

function FundingRowView({ row }: { readonly row: FundingRow }) {
  return (
    <tr className="tbl__row">
      <th scope="row" className="tbl__td tbl__td--left tbl__sticky">
        {venueName(row.venue)}
      </th>
      <td className="tbl__td tbl__td--right">
        <Num tone={toneOf(row.rate_8h_pct)}>{fmtFunding(row.rate_8h_pct)}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Num tone={row.interval_h === null ? "na" : "flat"}>
          {row.interval_h === null ? "—" : `${row.interval_h}h`}
        </Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Delta value={row.d1} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Delta value={row.d4} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Delta value={row.d24} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Pct value={row.oi_d4_pct} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Pct value={row.px_d4_pct} />
      </td>
      <td className="tbl__td tbl__td--left">
        <StateTag row={row} />
      </td>
    </tr>
  );
}

const HEADERS: readonly (readonly [string, "left" | "right", string?])[] = [
  ["场所", "left"],
  ["8h 等效", "right", "当前费率折成 8 小时等效（Hyperliquid 每小时结算 ×8）"],
  ["结算", "right", "该合约实际结算间隔"],
  ["Δ1h", "right", "较 1 小时前的变化，百分点"],
  ["Δ4h", "right", "较 4 小时前的变化，百分点"],
  ["Δ24h", "right", "较 24 小时前的变化，百分点"],
  ["OI 4h", "right", "本所 OI（币数量）近 4 小时变化"],
  ["价 4h", "right", "本所永续价格近 4 小时涨跌"],
  ["状态", "left"],
];

/** 资金费率卡：订阅 derivatives 块。 */
export function FundingCard() {
  return (
    <BlockPanel
      name="derivatives"
      card="funding"
      title="资金费率"
      className="panel--flush"
      note={(block) =>
        `状态为自定基线：费率水位 × 4h OI 方向 × 4h 价格方向，规则 ${block.rule_version}。费率统一折成 8 小时等效。`
      }
    >
      {(block) => (
        <div className="tblwrap">
          <table className="tbl">
            <thead>
              <tr>
                {HEADERS.map(([label, align, title], index) => (
                  <HintTh
                    key={label}
                    scope="col"
                    hint={title}
                    className={`tbl__th tbl__th--${align}${index === 0 ? " tbl__sticky" : ""}`}
                  >
                    {label}
                  </HintTh>
                ))}
              </tr>
            </thead>
            <tbody>
              {block.funding.map((row) => (
                <FundingRowView key={row.venue} row={row} />
              ))}
            </tbody>
          </table>
        </div>
      )}
    </BlockPanel>
  );
}

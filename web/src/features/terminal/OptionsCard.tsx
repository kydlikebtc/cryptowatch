import { useLivePrice } from "../../app/hooks.ts";
import { HintTh } from "../../components/HintTh.tsx";
import { InfoTip } from "../../components/InfoTip.tsx";
import { Num } from "../../components/Num.tsx";
import type { ExpiryRow, OptionsBlock } from "../../contract/index.ts";
import { fmtPct, fmtRatio, toneOf } from "../../lib/format.ts";
import { fmtBtc, fmtExpiry, fmtHours, fmtLevel, fmtSigned, fmtUsdMSigned } from "../../lib/formatMarket.ts";
import { BlockPanel } from "./BlockPanel.tsx";
import { GexChartView } from "./GexChartView.tsx";

function Stat({ label, children, title }: { readonly label: string; readonly children: React.ReactNode; readonly title?: string }) {
  return (
    <div className="stat" title={title}>
      <dt className="stat__label">
        <InfoTip text={title}>{label}</InfoTip>
      </dt>
      <dd className="stat__value num">{children}</dd>
    </div>
  );
}

function Summary({ block }: { readonly block: OptionsBlock }) {
  return (
    <dl className="stats stats--row">
      <Stat label="DVOL">{fmtRatio(block.dvol)}</Stat>
      <Stat label="25Δ 偏度 (7 日)" title="IV(25Δ put) − IV(25Δ call)，正值表示看跌期权更贵；在 7 日前后两个交割日之间按剩余时间插值，只有一侧时取那一个">
        <span className={`tone-${toneOf(block.skew_25d_7d)}`}>{fmtSigned(block.skew_25d_7d, 2)}</span>
      </Stat>
      <Stat label="P/C (OI)">{fmtRatio(block.pc_ratio_oi)}</Stat>
      <Stat label="全链 GEX" title="每 1% 波动对应的做市商对冲量，百万美元">
        <span className={`tone-${toneOf(block.gex_total_m)}`}>{fmtUsdMSigned(block.gex_total_m)}</span>
      </Stat>
      <Stat label="Gamma 翻转">{fmtLevel(block.gamma_flip)}</Stat>
    </dl>
  );
}

function Level({ value }: { readonly value: number | null }) {
  return <Num tone={value === null ? "na" : "flat"}>{fmtLevel(value)}</Num>;
}

function ExpiryRowView({ row }: { readonly row: ExpiryRow }) {
  return (
    <tr className="tbl__row">
      <th scope="row" className="tbl__td tbl__td--left tbl__sticky num" title={row.expiry}>
        {fmtExpiry(row.expiry)}
      </th>
      <td className="tbl__td tbl__td--right">
        <Num>{fmtHours(row.rem_h)}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Num>{fmtBtc(row.oi_btc)}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Num>{fmtPct(row.oi_share * 100, { digits: 1, signed: false })}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Level value={row.max_pain} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Level value={row.call_wall} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Level value={row.put_wall} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Level value={row.expected_move_dn} /> ~ <Level value={row.expected_move_up} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Num tone={row.atm_iv === null ? "na" : "flat"}>{fmtRatio(row.atm_iv, 1)}</Num>
      </td>
    </tr>
  );
}

const HEADERS: readonly (readonly [string, "left" | "right", string?])[] = [
  ["交割日", "left", "Deribit 当日 08:00 UTC 交割"],
  ["剩余", "right"],
  ["OI (BTC)", "right"],
  ["占比", "right", "该交割日 OI 占全链的比例"],
  ["痛点", "right", "使期权买方总内在价值最小的行权价"],
  ["看涨墙", "right", "看涨 OI 最大的行权价"],
  ["看跌墙", "right", "看跌 OI 最大的行权价"],
  ["预期波动区间", "right", "现价 ± 现价 × 平值 IV × √T"],
  ["平值 IV", "right"],
];

function ExpiryTable({ rows }: { readonly rows: readonly ExpiryRow[] }) {
  if (rows.length === 0) return <p className="tone-na options__empty">暂无交割日数据</p>;
  return (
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
          {rows.map((row) => (
            <ExpiryRowView key={row.expiry} row={row} />
          ))}
        </tbody>
      </table>
    </div>
  );
}

function OptionsBody({ block }: { readonly block: OptionsBlock }) {
  const live = useLivePrice();
  return (
    <>
      <Summary block={block} />
      <ExpiryTable rows={block.expiries} />
      <div className="subhead">
        <h3 className="subhead__title">按行权价的 GEX</h3>
        <span className="subhead__hint">柱向上为正 Gamma（抑制波动），向下为负 Gamma（放大波动）</span>
      </div>
      <GexChartView profile={block.gex_profile} gammaFlip={block.gamma_flip} price={live.price} />
    </>
  );
}

/** 期权卡：各交割日表 + 按行权价的 GEX 柱图。订阅 options 块。 */
export function OptionsCard() {
  return (
    <BlockPanel
      name="options"
      card="options"
      title={"期权 · Deribit"}
      className="panel--flush"
      note={(block) => `${block.dealer_assumption}。希腊值按 Black-76 由标记 IV 自算，规则 ${block.rule_version}。`}
    >
      {(block) => <OptionsBody block={block} />}
    </BlockPanel>
  );
}

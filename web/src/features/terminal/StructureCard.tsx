import { useLivePrice } from "../../app/hooks.ts";
import { HintTh } from "../../components/HintTh.tsx";
import { InfoTip } from "../../components/InfoTip.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import { VP_PERIODS } from "../../contract/index.ts";
import type { NakedPoc, StructureBlock, VaRel, VpLevels, VpPeriod } from "../../contract/index.ts";
import { ACCUMULATING, distPct, fmtBtc, fmtLevel } from "../../lib/formatMarket.ts";
import { BlockPanel } from "./BlockPanel.tsx";
import { venueName } from "./venues.ts";

const PERIOD_TEXT: Readonly<Record<VpPeriod, string>> = { month: "月", week: "周", day: "日" };
const REL_TEXT: Readonly<Record<VaRel, string>> = {
  above: "价值区上方",
  inside: "价值区内",
  below: "价值区下方",
};

const SHORT_HISTORY = "K 线回补不足一个完整周期";

function VpRow({ label, levels }: { readonly label: string; readonly levels: VpLevels | null }) {
  if (levels === null) {
    return (
      <tr className="tbl__row">
        <th scope="row" className="tbl__td tbl__td--left tbl__sticky">
          {label}
        </th>
        <td className="tbl__td tbl__td--left tone-na" colSpan={5} title={SHORT_HISTORY}>
          <InfoTip text={SHORT_HISTORY}>{ACCUMULATING}</InfoTip>
        </td>
      </tr>
    );
  }
  return (
    <tr className="tbl__row">
      <th scope="row" className="tbl__td tbl__td--left tbl__sticky">
        {label}
      </th>
      <td className="tbl__td tbl__td--right">
        <Num>{fmtLevel(levels.val)}</Num>
      </td>
      <td className="tbl__td tbl__td--right vp__poc">
        <Num>{fmtLevel(levels.poc)}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Num>{fmtLevel(levels.vah)}</Num>
      </td>
      <td className="tbl__td tbl__td--left">
        {levels.va_rel === null ? (
          <span className="tone-na">—</span>
        ) : (
          <span className={`varel varel--${levels.va_rel}`}>{REL_TEXT[levels.va_rel]}</span>
        )}
      </td>
      <td className="tbl__td tbl__td--right" title={`档宽 $${levels.bin_usd}`}>
        <Num>{fmtBtc(levels.volume_btc)}</Num>
      </td>
    </tr>
  );
}

function VpTable({ block }: { readonly block: StructureBlock }) {
  return (
    <div className="tblwrap">
      <table className="tbl">
        <thead>
          <tr>
            <th scope="col" className="tbl__th tbl__th--left tbl__sticky">
              周期
            </th>
            <HintTh scope="col" className="tbl__th tbl__th--right" hint="价值区下沿">
              VAL
            </HintTh>
            <HintTh scope="col" className="tbl__th tbl__th--right" hint="成交量最大的价位">
              POC
            </HintTh>
            <HintTh scope="col" className="tbl__th tbl__th--right" hint="价值区上沿">
              VAH
            </HintTh>
            <th scope="col" className="tbl__th tbl__th--left">
              现价位置
            </th>
            <th scope="col" className="tbl__th tbl__th--right">
              成交量 (BTC)
            </th>
          </tr>
        </thead>
        <tbody>
          {VP_PERIODS.flatMap((period) => [
            <VpRow key={`${period}-cur`} label={`本${PERIOD_TEXT[period]}`} levels={block.vp[period].cur} />,
            <VpRow key={`${period}-prev`} label={`上${PERIOD_TEXT[period]}`} levels={block.vp[period].prev} />,
          ])}
        </tbody>
      </table>
    </div>
  );
}

function NakedPocs({ pocs, price }: { readonly pocs: readonly NakedPoc[]; readonly price: number | null }) {
  if (pocs.length === 0) return <p className="npoc npoc--empty tone-na">回看范围内没有未被触及的 POC</p>;
  return (
    <ul className="npoc" aria-label="裸 POC">
      {pocs.map((poc) => (
        <li key={`${poc.period}-${poc.period_start_ms}`} className="npoc__item">
          <span className={`npoc__period npoc__period--${poc.period}`}>{PERIOD_TEXT[poc.period]}</span>
          <Num>{fmtLevel(poc.price)}</Num>
          <Pct value={distPct(poc.price, price)} />
          <span className="npoc__age">
            {poc.age_periods} 个{PERIOD_TEXT[poc.period]}前
          </span>
        </li>
      ))}
    </ul>
  );
}

function StructureBody({ block }: { readonly block: StructureBlock }) {
  const live = useLivePrice();
  return (
    <>
      <VpTable block={block} />
      <div className="subhead">
        <h3 className="subhead__title">裸 POC</h3>
        <span className="subhead__hint">历史周期的 POC，此后价格从未进入该 POC 所在价格档；百分比为距现价</span>
      </div>
      <NakedPocs pocs={block.naked_pocs} price={live.price} />
    </>
  );
}

/** 结构卡：月 / 周 / 日成交量分布三线与裸 POC。订阅 structure 块。 */
export function StructureCard() {
  return (
    <BlockPanel
      name="structure"
      card="structure"
      title="成交量分布 · 三线"
      className="panel--flush"
      note={(block) =>
        `合成成交量来自 ${block.venues_used.map(venueName).join("、") || "—"} 永续；每根 1 分钟 K 线的量均匀摊到其高低点之间的价格档，价值区从 POC 向两侧扩展到规则设定的累计占比（自定基线）。周期按 UTC 切分。`
      }
    >
      {(block) => <StructureBody block={block} />}
    </BlockPanel>
  );
}

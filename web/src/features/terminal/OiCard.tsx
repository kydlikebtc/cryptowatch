import { InfoTip } from "../../components/InfoTip.tsx";
import { Num, Pct } from "../../components/Num.tsx";
import type { DerivativesBlock, OiFlow, OiRow } from "../../contract/index.ts";
import { fmtUsdM, toneOf } from "../../lib/format.ts";
import { ACCUMULATING, fmtBtc } from "../../lib/formatMarket.ts";
import { BlockPanel } from "./BlockPanel.tsx";
import { isLegacyDerivatives } from "./legacyDerivatives.ts";
import { OI_FLOW_KEYS, OI_FLOW_LABEL, flowSegments } from "./oiFlow.ts";
import { venueName } from "./venues.ts";

/** 没有成交流（CVD）的场所：归因永远为空；其余场所归因为空，是近 24 个整点小时里可归因的不够多（刚接入、断过线都会这样）。 */
const NO_FLOW_VENUES: ReadonlySet<string> = new Set(["hyperliquid"]);

const SHORT_HISTORY = "近 24 个整点小时里，持仓与买卖量都有数的不到 20 个，先不归因";
const NO_FLOW = "该场所没有成交流（CVD），无法归因";
const MISSING_HINT = "合计里没有算上它，数字会比平时小";

function FlowBar({ flow, venue }: { readonly flow: OiFlow | null; readonly venue: string }) {
  if (flow === null) {
    if (!NO_FLOW_VENUES.has(venue)) {
      return (
        <InfoTip text={SHORT_HISTORY} title={SHORT_HISTORY} className="tone-na">
          {ACCUMULATING}
        </InfoTip>
      );
    }
    return (
      <InfoTip text={NO_FLOW} title={NO_FLOW} className="tone-na">
        无成交流
      </InfoTip>
    );
  }
  const segments = flowSegments(flow);
  if (segments.length === 0) return <span className="tone-na">—</span>;
  const summary = segments.map((s) => `${OI_FLOW_LABEL[s.key]} ${fmtBtc(s.value)}`).join("，");
  return (
    <svg className="flowbar" viewBox="0 0 100 8" preserveAspectRatio="none" role="img" aria-label={summary}>
      <title>{summary}</title>
      {segments.map((s) => (
        <rect key={s.key} className={`flowbar__seg flowbar__seg--${s.key}`} x={s.x} y={0} width={s.sharePct} height={8} />
      ))}
    </svg>
  );
}

/** 空值的说明：单个场所是历史还不够（积累中）；合计行是这会儿没法合计（—）。 */
function SignedBtc({ value, empty }: { readonly value: number | null; readonly empty: string }) {
  if (value === null) return <span className="tone-na">{empty}</span>;
  return <Num tone={toneOf(value)}>{fmtBtc(value, { signed: true })}</Num>;
}

/** 合计行缺了哪几家：合计里没有它们，数字会比平时小，必须点名。旧快照没有这一项，不显示。 */
function MissingTag({ venues }: { readonly venues: OiRow["missing_venues"] }) {
  if (venues.length === 0) return null;
  return (
    <InfoTip text={MISSING_HINT} title={MISSING_HINT} className="ptag ptag--delayed oi__missing">
      缺 {venues.map(venueName).join("、")}
    </InfoTip>
  );
}

function OiRowView({ row }: { readonly row: OiRow }) {
  const empty = row.venue === "total" ? "—" : ACCUMULATING;
  return (
    <tr className={row.venue === "total" ? "tbl__row tbl__row--total" : "tbl__row"}>
      <th scope="row" className="tbl__td tbl__td--left tbl__sticky">
        {venueName(row.venue)}
        <MissingTag venues={row.missing_venues} />
      </th>
      <td className="tbl__td tbl__td--right">
        <Num tone={row.oi_btc === null ? "na" : "flat"}>{fmtBtc(row.oi_btc)}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <Num tone={row.oi_usd_m === null ? "na" : "flat"}>{fmtUsdM(row.oi_usd_m)}</Num>
      </td>
      <td className="tbl__td tbl__td--right">
        <SignedBtc value={row.d4_btc} empty={empty} />
      </td>
      <td className="tbl__td tbl__td--right">
        <SignedBtc value={row.d24_btc} empty={empty} />
      </td>
      <td className="tbl__td tbl__td--right">
        <Pct value={row.d24_pct} />
      </td>
      <td className="tbl__td tbl__td--left oi__flow">
        <FlowBar flow={row.flow_24h} venue={row.venue} />
      </td>
      <td className="tbl__td tbl__td--left oi__verdict">{row.verdict ?? <span className="tone-na">—</span>}</td>
    </tr>
  );
}

function FlowLegend() {
  return (
    <ul className="legend" aria-label="24h 归因图例">
      {OI_FLOW_KEYS.map((key) => (
        <li key={key} className="legend__item">
          <span className={`legend__swatch flowbar__seg--${key}`} aria-hidden="true" />
          {OI_FLOW_LABEL[key]}
        </li>
      ))}
    </ul>
  );
}

const HEADERS: readonly (readonly [string, "left" | "right"])[] = [
  ["场所", "left"],
  ["OI (BTC)", "right"],
  ["名义", "right"],
  ["Δ4h", "right"],
  ["Δ24h", "right"],
  ["Δ24h%", "right"],
  ["24h 归因", "left"],
  ["结论", "left"],
];

/** 合计怎么算：旧快照缺一家就整行不合计，现在是有几家算几家并点名。 */
function totalNote(block: DerivativesBlock): string {
  if (isLegacyDerivatives(block)) {
    return "这份旧快照的合计要五个场所全部有数，任一场所缺数据就不合计（显示「—」）。";
  }
  return "合计是当前有数的场所之和，缺了哪家会在行首标出，这时合计会比平时小；变化量只在两端是同一组场所时才给，否则显示「—」。";
}

/** 全所 OI 卡：订阅 derivatives 块。 */
export function OiCard() {
  return (
    <BlockPanel
      name="derivatives"
      card="oi"
      title="全所 OI"
      className="panel--flush"
      note={(block) =>
        `持仓量统一为单边口径（一张合约只算一次）：Bybit 取单边字段，Hyperliquid 接口值是多空两侧之和，已除以 2。归因口径：逐小时按 价↑OI↑=开多、价↓OI↓=平多、价↓OI↑=开空、价↑OI↓=平空 累计 |ΔOI|，小时涨跌按该小时开盘到收盘算；价格没动、或 CVD 与价格反向的小时记为不明；归因只到上一个整点，Δ24h 则算到最新一刻，两者不必相等。OKX 某小时的逐分钟买卖量不全时，改用交易所公布的小时值；币本位按张数的变化算、再折成币，不把价格涨跌算成开平仓。Hyperliquid 暂无成交流。${totalNote(block)}归因合计只含有成交流的场所。`
      }
    >
      {(block) => (
        <>
          <div className="tblwrap">
            <table className="tbl">
              <thead>
                <tr>
                  {HEADERS.map(([label, align], index) => (
                    <th
                      key={label}
                      scope="col"
                      className={`tbl__th tbl__th--${align}${index === 0 ? " tbl__sticky" : ""}`}
                    >
                      {label}
                    </th>
                  ))}
                </tr>
              </thead>
              <tbody>
                {block.oi.map((row) => (
                  <OiRowView key={row.venue} row={row} />
                ))}
              </tbody>
            </table>
          </div>
          <FlowLegend />
        </>
      )}
    </BlockPanel>
  );
}

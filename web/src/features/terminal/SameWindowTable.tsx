import { Num } from "../../components/Num.tsx";
import { APP_CONFIG } from "../../config.ts";
import type { FlowWindow } from "../../contract/index.ts";
import { fmtTime, toneOf } from "../../lib/format.ts";
import { ACCUMULATING, fmtBtc } from "../../lib/formatMarket.ts";
import { leanOf, windowVerdict } from "./sameWindow.ts";

const TITLE = "同一时段：现货对合约";
/** 三行都没有数：可能是停更，也可能是刚开始攒，数据里分不开，所以不写「积累中」；回放时那一刻不会再变，也不说会恢复。 */
const NOTHING = "币安现货或合约的分钟数据停更或还不够，这一刻算不出。";
const { evenShare } = APP_CONFIG.terminal.sameWindow;

/** 净买入：正数是主动买得多。几乎持平时不上色，免得把噪声看成方向。 */
function Net({ net, vol }: { readonly net: number | null; readonly vol: number | null }) {
  if (net === null) return <span className="tone-na">{ACCUMULATING}</span>;
  const tone = leanOf(net, vol, evenShare) === "even" ? "flat" : toneOf(net);
  return (
    <span title={vol === null ? undefined : `同时段成交 ${fmtBtc(vol)} BTC`}>
      <Num tone={tone}>{fmtBtc(net, { signed: true })}</Num>
    </span>
  );
}

function WindowRow({ row }: { readonly row: FlowWindow }) {
  const verdict = windowVerdict(row, evenShare);
  return (
    <tr>
      <th scope="row">近 {row.hours} 小时</th>
      <td>
        <Net net={row.spot_net_btc} vol={row.spot_vol_btc} />
      </td>
      <td>
        <Net net={row.perp_net_btc} vol={row.perp_vol_btc} />
      </td>
      <td>
        {verdict === null ? (
          <span className="tone-na">—</span>
        ) : (
          <span className={verdict.opposite ? "ptag ptag--hot" : undefined}>{verdict.text}</span>
        )}
      </td>
    </tr>
  );
}

/** 至少有一行有数时的表格。 */
function WindowTable({ windows, endMs }: { readonly windows: readonly FlowWindow[]; readonly endMs: number }) {
  return (
    <>
      <table className="lvls" aria-label={TITLE}>
        <thead>
          <tr>
            <th scope="col">截至 {fmtTime(endMs)}</th>
            <th scope="col">现货净买入</th>
            <th scope="col">合约净买入</th>
            <th scope="col">说明</th>
          </tr>
        </thead>
        <tbody>
          {windows.map((row) => (
            <WindowRow key={row.hours} row={row} />
          ))}
        </tbody>
      </table>
      <p className="spot__scope">只算币安，两边起止时刻完全相同；单位 BTC，负数是净卖出。</p>
    </>
  );
}

/** 同一时段里币安现货与币安合约的主动净买入，并排放。旧快照没有这一项，整段不显示。 */
export function SameWindowTable({ windows }: { readonly windows: readonly FlowWindow[] }) {
  if (windows.length === 0) return null;
  // 三行的截止时刻相同，但数据不够的那一行没有：取第一个有的。
  const endMs = windows.find((row) => row.end_ms !== null)?.end_ms ?? null;
  return (
    <section className="spot__venue">
      <h3 className="spot__name">{TITLE}</h3>
      {endMs === null ? <p className="tone-na">{NOTHING}</p> : <WindowTable windows={windows} endMs={endMs} />}
    </section>
  );
}

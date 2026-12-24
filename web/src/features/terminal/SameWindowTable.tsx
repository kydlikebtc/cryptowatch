import { Num } from "../../components/Num.tsx";
import { APP_CONFIG } from "../../config.ts";
import type { FlowWindow } from "../../contract/index.ts";
import { fmtTime, toneOf } from "../../lib/format.ts";
import { ACCUMULATING, fmtBtc } from "../../lib/formatMarket.ts";
import { leanOf, windowVerdict } from "./sameWindow.ts";

const TITLE = "同一时段：现货对合约";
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

/** 同一时段里币安现货与币安合约的主动净买入，并排放。旧快照没有这一项，整段不显示。 */
export function SameWindowTable({ windows }: { readonly windows: readonly FlowWindow[] }) {
  const [first] = windows;
  if (first === undefined) return null;
  return (
    <section className="spot__venue">
      <h3 className="spot__name">{TITLE}</h3>
      <table className="lvls" aria-label={TITLE}>
        <thead>
          <tr>
            <th scope="col">{first.end_ms === null ? "时段" : `截至 ${fmtTime(first.end_ms)}`}</th>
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
    </section>
  );
}

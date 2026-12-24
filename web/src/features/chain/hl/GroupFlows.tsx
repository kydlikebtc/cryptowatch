import { Num } from "../../../components/Num.tsx";
import type { GroupFlow, TagGroup } from "../../../contract/index.ts";
import { fmtInt, toneOf } from "../../../lib/format.ts";
import { fmtBtc } from "../../../lib/formatMarket.ts";
import { GROUP_TEXT } from "./hlModel.ts";

/** 一个窗口占两格：自己加减仓、追踪范围变化。算不出时写「未知」，不写 0。 */
function FlowCells({ flow }: { readonly flow: GroupFlow | null }) {
  if (flow === null) {
    return (
      <td colSpan={2} className="tone-na">
        未知
      </td>
    );
  }
  return (
    <>
      <td>
        <Num tone={toneOf(flow.traded_net_btc)}>{fmtBtc(flow.traded_net_btc, { signed: true })}</Num>
        <div className="chint">{fmtInt(flow.traded_n)} 户动过</div>
      </td>
      <td className="num">{fmtBtc(flow.enrolled_net_btc, { signed: true })}</td>
    </>
  );
}

interface GroupFlowsProps {
  readonly groups: readonly TagGroup[];
  readonly symbol: string;
}

/** 各群体净持仓在近 1 / 24 小时里变了多少，分成「自己加减仓」与「追踪范围变化」两部分。 */
export function GroupFlows({ groups, symbol }: GroupFlowsProps) {
  return (
    <div className="tblwrap">
      <table className="lvls ctags" aria-label="各群体净变化">
        <thead>
          <tr>
            <th scope="col">净变化（{symbol}）</th>
            <th scope="col">1h 加减仓</th>
            <th scope="col">1h 追踪范围</th>
            <th scope="col">24h 加减仓</th>
            <th scope="col">24h 追踪范围</th>
          </tr>
        </thead>
        <tbody>
          {groups.map((group) => (
            <tr key={group.tag}>
              <th scope="row">{GROUP_TEXT[group.tag]}</th>
              <FlowCells flow={group.flow_1h} />
              <FlowCells flow={group.flow_24h} />
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

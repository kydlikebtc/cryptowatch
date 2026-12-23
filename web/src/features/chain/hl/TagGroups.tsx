import { Num } from "../../../components/Num.tsx";
import type { TagGroup } from "../../../contract/index.ts";
import { fmtInt, fmtUsdM, toneOf } from "../../../lib/format.ts";
import { fmtUsdMSigned } from "../../../lib/formatMarket.ts";
import { GROUP_TEXT } from "./hlModel.ts";

/** 各群体当前的多空持仓。鲸与标签有重叠，所以不给合计行。 */
export function TagGroups({ groups }: { readonly groups: readonly TagGroup[] }) {
  return (
    <div className="tblwrap">
      <table className="lvls ctags" aria-label="各群体当前持仓">
        <thead>
          <tr>
            <th scope="col">群体</th>
            <th scope="col">户数</th>
            <th scope="col">多头</th>
            <th scope="col">空头</th>
            <th scope="col">净持仓</th>
          </tr>
        </thead>
        <tbody>
          {groups.map((group) => {
            const net = group.long_usd_m - group.short_usd_m;
            return (
              <tr key={group.tag}>
                <th scope="row">{GROUP_TEXT[group.tag]}</th>
                <td className="num">{fmtInt(group.n)}</td>
                <td className="num">{fmtUsdM(group.long_usd_m)}</td>
                <td className="num">{fmtUsdM(group.short_usd_m)}</td>
                <td>
                  <Num tone={toneOf(net)}>{fmtUsdMSigned(net)}</Num>
                </td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}

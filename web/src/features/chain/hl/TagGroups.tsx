import { Num } from "../../../components/Num.tsx";
import type { PositionSide, TagGroup } from "../../../contract/index.ts";
import { fmtInt, fmtUsdM, toneOf } from "../../../lib/format.ts";
import { fmtLevel, fmtUsdMSigned } from "../../../lib/formatMarket.ts";
import { GROUP_TEXT, groupSide, winText } from "./hlModel.ts";

interface SideCellProps {
  readonly group: TagGroup;
  readonly side: PositionSide;
}

/** 一侧的金额、户数、加权均价与浮盈亏。旧快照没有明细，写「—」；这一侧没人持仓时直接写明。 */
function SideCell({ group, side }: SideCellProps) {
  const { usdM, n, avgPx, upnlUsdM, winPct } = groupSide(group, side);
  return (
    <td className="num ctags__side">
      {fmtUsdM(usdM)}
      {n === 0 ? (
        <div className="chint">无持仓</div>
      ) : (
        <>
          <div className="chint">
            <span>{fmtInt(n)} 户 ·</span> <span>均价 {fmtLevel(avgPx)}</span>
          </div>
          <div className="chint">
            <span>
              浮盈亏 <Num tone={toneOf(upnlUsdM)}>{fmtUsdMSigned(upnlUsdM)}</Num> ·
            </span>{" "}
            <span>{winText(winPct)}</span>
          </div>
        </>
      )}
    </td>
  );
}

/** 各群体当前的多空持仓，左右对照。鲸与标签有重叠，所以不给合计行。 */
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
                <SideCell group={group} side="long" />
                <SideCell group={group} side="short" />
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

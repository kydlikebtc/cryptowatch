import { useState } from "react";

import type { SweptBand } from "../../../contract/index.ts";
import { fmtDateTime } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { CHAIN_CONFIG } from "../chainConfig.ts";
import { MoreButton } from "../shared/MoreButton.tsx";
import { ScrollHint } from "../shared/ScrollHint.tsx";
import { SideTag } from "../shared/SideTag.tsx";
import { PROFILE_TEXT, sweptActualText, sweptModelText } from "./liqEstModel.ts";

const HEADERS: readonly (readonly [string, string?])[] = [
  ["时间"],
  ["方向"],
  ["价位"],
  ["参数档"],
  ["被扫前强度", "0–100 的相对强度"],
  ["模型预计", "校准达标之前不给金额"],
  ["实际强平", "触及前后 5 分钟各所公布的强平额；含抽样流时只是下限，写「≥」"],
];

export interface SweptBandsProps {
  readonly rows: readonly SweptBand[];
  readonly calibrated: boolean;
  /** 模型在跑（至少一所参与）；没在跑时空列表不等于「没有被扫到」。 */
  readonly ready: boolean;
}

function Row({ row, calibrated }: { readonly row: SweptBand; readonly calibrated: boolean }) {
  return (
    <tr data-testid="swept-band">
      <th scope="row" className="num">
        {fmtDateTime(row.ts_ms)}
      </th>
      <td>
        <SideTag side={row.side} />
      </td>
      <td className="num">{fmtLevel(row.px)}</td>
      <td>{PROFILE_TEXT[row.profile]}</td>
      <td className="num">{row.rel.toFixed(0)}</td>
      <td className={calibrated ? "num" : "tone-na"}>{sweptModelText(row, calibrated)}</td>
      <td className={row.actual_usd_m === null ? "tone-na" : "num"}>{sweptActualText(row)}</td>
    </tr>
  );
}

/** 已扫带的对照：模型预计了多少、实际强平了多少，让人自己判断准不准。 */
export function SweptBands({ rows, calibrated, ready }: SweptBandsProps) {
  const [expanded, setExpanded] = useState(false);
  const collapsed = CHAIN_CONFIG.collapsed.swept;
  if (rows.length === 0) {
    return <p className="tone-na">{ready ? "近期没有估算带被价格扫到" : "积累中：模型还没有运行，没有可对照的带"}</p>;
  }
  return (
    <>
      <ScrollHint />
      <div className="tblwrap">
        <table className="lvls eswept" aria-label="已扫的估算带">
          <thead>
            <tr>
              {HEADERS.map(([label, title]) => (
                <th key={label} scope="col" title={title}>
                  {label}
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {(expanded ? rows : rows.slice(0, collapsed)).map((row) => (
              <Row key={`${row.ts_ms}:${row.profile}:${row.side}:${row.px}`} row={row} calibrated={calibrated} />
            ))}
          </tbody>
        </table>
      </div>
      <MoreButton
        total={rows.length}
        collapsed={collapsed}
        expanded={expanded}
        unit="条已扫带"
        onToggle={() => {
          setExpanded(!expanded);
        }}
      />
    </>
  );
}

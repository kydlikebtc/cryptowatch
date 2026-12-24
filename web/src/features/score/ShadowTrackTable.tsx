import { Num } from "../../components/Num.tsx";
import type { ShadowTrack } from "../../contract/index.ts";
import { agreeText, parallelText, trackLines } from "./evidenceModel.ts";

const NAMES = ["线上", "影子"] as const;

/** 影子对照：两版并排。样本不足时只给个数，不给收益。 */
export function ShadowTrackTable({ track }: { readonly track: ShadowTrack }) {
  return (
    <div className="scorecard__track">
      <p>
        <strong>{parallelText(track)}</strong> · {agreeText(track)}
      </p>
      <div className="tblwrap">
        <table className="tbl tbl--compact" aria-label="线上与影子对照">
          <thead>
            <tr>
              <th scope="col" className="tbl__th tbl__th--left tbl__sticky">
                指标
              </th>
              {track.rows.map((row, index) => (
                <th key={NAMES[index]} scope="col" className="tbl__th tbl__th--right">
                  {NAMES[index]}
                  <span className="scorecard__sub num">{row.scorer_version}</span>
                </th>
              ))}
            </tr>
          </thead>
          <tbody>
            {trackLines(track).map((line) => (
              <tr key={line.label} className="tbl__row">
                <th scope="row" className="tbl__td tbl__td--left tbl__sticky">
                  {line.label}
                </th>
                {line.cells.map((cell, index) => (
                  <td key={NAMES[index]} className="tbl__td tbl__td--right">
                    <Num tone={cell.tone}>{cell.text}</Num>
                  </td>
                ))}
              </tr>
            ))}
          </tbody>
        </table>
      </div>
      <p className="scorecard__hint">
        只统计两版都算过的正式格。顺向收益每 4 小时取一次，24 小时的窗口互相重叠，真正独立的次数大约只有六分之一，不能当作显著性证明。
      </p>
    </div>
  );
}

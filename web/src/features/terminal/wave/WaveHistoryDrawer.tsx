import { Drawer } from "../../../components/Drawer.tsx";
import { Pct } from "../../../components/Num.tsx";
import type { WaveSegment } from "../../../contract/index.ts";
import { fmtDateTime } from "../../../lib/format.ts";
import { DirMark } from "../DirMark.tsx";
import { fmtBoxHours } from "../range/rangeModel.ts";
import { PHASE_LABEL, historyLatestFirst } from "./waveModel.ts";

export interface WaveHistoryDrawerProps {
  readonly history: readonly WaveSegment[];
  /** 阶段划分所用的结构规则版本（range 块的 rule_version），写进口径小字。 */
  readonly ruleVersion: string;
  readonly onClose: () => void;
}

function HeadCell({ label, align }: { readonly label: string; readonly align: "left" | "right" }) {
  return (
    <th scope="col" className={`tbl__th tbl__th--${align}`}>
      {label}
    </th>
  );
}

function SegmentRow({ segment }: { readonly segment: WaveSegment }) {
  return (
    <tr className="tbl__row">
      <th scope="row" className="tbl__td tbl__td--left">
        <span className={`wave__phase wave__phase--${segment.phase_code}`}>{PHASE_LABEL[segment.phase_code]}</span>
      </th>
      <td className="tbl__td tbl__td--left">
        <DirMark dir={segment.dir} wording="move" />
      </td>
      <td className="tbl__td tbl__td--left num">
        {fmtDateTime(segment.start_ms)} → {fmtDateTime(segment.end_ms)}
      </td>
      <td className="tbl__td tbl__td--right num">{fmtBoxHours(segment.duration_h)}</td>
      <td className="tbl__td tbl__td--right">
        <Pct value={segment.change_pct} />
      </td>
    </tr>
  );
}

/** 「波段历程」抽屉：最近结束的阶段排最前，每段给出方向、起止、时长与涨跌幅。 */
export function WaveHistoryDrawer({ history, ruleVersion, onClose }: WaveHistoryDrawerProps) {
  return (
    <Drawer title="波段历程" meta={`最近 ${history.length} 段已结束的阶段`} onClose={onClose}>
      <div className="tblwrap">
        <table className="tbl tbl--compact">
          <thead>
            <tr>
              <HeadCell label="阶段" align="left" />
              <HeadCell label="破位方向" align="left" />
              <HeadCell label="起止" align="left" />
              <HeadCell label="时长" align="right" />
              <HeadCell label="涨跌幅" align="right" />
            </tr>
          </thead>
          <tbody>
            {historyLatestFirst(history).map((segment) => (
              <SegmentRow key={segment.start_ms} segment={segment} />
            ))}
          </tbody>
        </table>
      </div>
      <p className="panel__note">
        涨跌幅是该段首尾收盘价之间的变化；阶段划分为自定基线（{ruleVersion}）。方向一栏是破位的方向：「破位失败」一段写的是没成的那次破位往哪边。
      </p>
    </Drawer>
  );
}

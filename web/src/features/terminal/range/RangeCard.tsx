import { useLivePrice } from "../../../app/hooks.ts";
import { Pct } from "../../../components/Num.tsx";
import type { PrevRange, RangeInfo } from "../../../contract/index.ts";
import { fmtDateTime, fmtRatio } from "../../../lib/format.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { BlockPanel } from "../BlockPanel.tsx";
import { dirText } from "../dir.ts";
import { DirMark } from "../DirMark.tsx";
import { BreakoutInfo } from "./BreakoutInfo.tsx";
import { DurationCompare, PositionBar } from "./RangeBars.tsx";
import { DEV_STATE_TEXT, activeBox, boxLevels, boxPosition, fmtBoxHours, usablePrice } from "./rangeModel.ts";
import type { ActiveBox, BoxPosition } from "./rangeModel.ts";

export type RangeFrame = "4h" | "1h";
const FRAME_LABEL: Readonly<Record<RangeFrame, string>> = { "4h": "4H", "1h": "1H" };

function Levels({
  box,
  price,
  frame,
}: {
  readonly box: ActiveBox;
  readonly price: number | null;
  readonly frame: string;
}) {
  return (
    <table className="lvls" aria-label={`${frame} 箱体五价位`}>
      <thead>
        <tr>
          <th scope="col">价位</th>
          <th scope="col">价格</th>
          <th scope="col">距现价</th>
        </tr>
      </thead>
      <tbody>
        {boxLevels(box, price).map((level) => (
          <tr key={level.key} className={`lvls__row lvls__row--${level.key}`}>
            <th scope="row">{level.label}</th>
            <td className="num">{fmtLevel(level.price)}</td>
            <td>
              <Pct value={level.distPct} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

interface PositionLineProps {
  readonly position: BoxPosition | null;
  readonly frame: RangeFrame;
  /** 实时价收到过但已延迟：位置用的是块里的读数。 */
  readonly delayed: boolean;
}

function PositionLine({ position, frame, delayed }: PositionLineProps) {
  if (position === null) {
    return (
      <p className="rbox__pos tone-na" data-testid={`range-pos-${frame}`}>
        暂时取不到现价，无法标出位置
      </p>
    );
  }
  return (
    <p className="rbox__pos" data-testid={`range-pos-${frame}`}>
      位置 <strong className="num">{position.pct.toFixed(1)}%</strong>
      {position.state === null ? "" : ` · ${DEV_STATE_TEXT[position.state]}`}
      {position.live ? (
        <span className="ptag ptag--live">实时</span>
      ) : (
        <span
          className="ptag ptag--snap"
          title={
            delayed
              ? "实时价已延迟，这是数据块生成那一刻的位置"
              : "没有实时价，这是数据块生成那一刻的位置"
          }
        >
          {delayed ? "价格延迟 · 生成时刻" : "生成时刻"}
        </span>
      )}
    </p>
  );
}

function InBox(props: {
  readonly info: RangeInfo;
  readonly box: ActiveBox;
  readonly frame: RangeFrame;
  readonly price: number | null;
  readonly delayed: boolean;
}) {
  const { info, box, frame, price, delayed } = props;
  const position = boxPosition(info, box, price);
  const label = FRAME_LABEL[frame];
  const prior = info.prior_breakout;
  return (
    <div className="rbox">
      <div className="rbox__head">
        <strong className="rbox__span num">
          {fmtLevel(box.low)} – {fmtLevel(box.high)}
        </strong>
        <span className="rbox__meta">
          箱宽 {fmtLevel(box.width)}
          {info.width_atr === null ? "" : `（${fmtRatio(info.width_atr)} × ATR）`} · 已持续 {fmtBoxHours(info.age_h)}
        </span>
      </div>
      <PositionBar box={box} position={position} />
      <PositionLine position={position} frame={frame} delayed={delayed} />
      <Levels box={box} price={price} frame={label} />
      {info.breakout === null ? null : <BreakoutInfo breakout={info.breakout} frame={label} price={price} />}
      {prior === null ? null : (
        <BreakoutInfo breakout={prior.breakout} frame={label} price={price} priorBox={prior.range} />
      )}
      <DurationCompare stats={info.duration_stats} />
    </div>
  );
}

function PrevBox({ prev }: { readonly prev: PrevRange }) {
  return (
    <div className="rprev" role="group" aria-label="前箱体">
      <span className="rprev__title">前箱体</span>
      <strong className="num">
        {fmtLevel(prev.low)} – {fmtLevel(prev.high)}
      </strong>
      <span>
        箱宽 {fmtLevel(prev.width_usd)} · 持续 {fmtBoxHours(prev.duration_h)}
      </span>
      <span>
        <DirMark dir={prev.exit_dir} /> {dirText(prev.exit_dir, "move")}破位结束于{" "}
        <span className="num">{fmtDateTime(prev.end_ms)}</span>
      </span>
    </div>
  );
}

function NoBox({
  info,
  frame,
  price,
}: {
  readonly info: RangeInfo;
  readonly frame: RangeFrame;
  readonly price: number | null;
}) {
  const label = FRAME_LABEL[frame];
  return (
    <div className="rbox rbox--none">
      <p className="rbox__idle">
        <strong>当前没有 {label} 箱体</strong>
        {info.wait_h === null ? null : <span> · 已等待 {fmtBoxHours(info.wait_h)}</span>}
      </p>
      {info.prev_range === null ? (
        <p className="tone-na">还没有出现过可以参考的前箱体</p>
      ) : (
        <PrevBox prev={info.prev_range} />
      )}
      {info.breakout === null ? null : <BreakoutInfo breakout={info.breakout} frame={label} price={price} />}
      <DurationCompare stats={info.duration_stats} />
    </div>
  );
}

function RangeBody({ info, frame }: { readonly info: RangeInfo; readonly frame: RangeFrame }) {
  const live = useLivePrice();
  const price = usablePrice(live);
  const box = activeBox(info);
  if (box === null) return <NoBox info={info} frame={frame} price={price} />;
  return <InBox info={info} box={box} frame={frame} price={price} delayed={live.freshness === "delayed"} />;
}

/** 4H / 1H 动态箱体卡：订阅 range 块，位置条与距现价随实时价移动。 */
export function RangeCard({ frame }: { readonly frame: RangeFrame }) {
  return (
    <BlockPanel
      name="range"
      card="range"
      title={`${FRAME_LABEL[frame]} 动态箱体`}
      className="panel--range"
      note={(block) =>
        `箱体识别、持续时间结论与黄金窗口为自定基线（${block.rule_version}），只用已收盘 K 线；位置与距现价按实时价现算，实时价延迟或没有时，位置用生成时刻的读数，距现价不显示；时长按小时向下取整。`
      }
    >
      {(block) => <RangeBody info={frame === "4h" ? block.range_4h : block.range_1h} frame={frame} />}
    </BlockPanel>
  );
}

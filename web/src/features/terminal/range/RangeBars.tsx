import { APP_CONFIG } from "../../../config.ts";
import type { DurationStats } from "../../../contract/index.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { DEV_STATE_TEXT, barGeometry, durationGeometry, durationSummary, fmtBoxHours } from "./rangeModel.ts";
import type { ActiveBox, BarGeometry, BoxPosition } from "./rangeModel.ts";

/** 位置条的画布（SVG 用户单位）；整体随卡片宽度等比缩放。 */
const BAR = { width: 400, top: 16, height: 14, labelY: 46 };
const VIEW_H = 50;

function positionLabel(position: BoxPosition | null): string {
  if (position === null) return "暂时取不到现价，无法标出位置";
  const state = position.state === null ? "" : `，${DEV_STATE_TEXT[position.state]}`;
  return `现价位于箱体的 ${position.pct.toFixed(1)}% 处${state}`;
}

function Marker({ x, clamped }: { readonly x: number; readonly clamped: "low" | "high" | null }) {
  const tip = BAR.top - 1;
  return (
    <g
      className={clamped === null ? "posbar__marker" : "posbar__marker posbar__marker--clamped"}
      data-testid="posbar-marker"
    >
      <path d={`M ${x} ${tip} l -5 -9 h 10 z`} />
      <line x1={x} x2={x} y1={tip} y2={BAR.top + BAR.height + 2} />
    </g>
  );
}

function LegendItem({ kind, label }: { readonly kind: string; readonly label: string }) {
  return (
    <li>
      <span className={`posleg__sw posleg__sw--${kind}`} />
      {label}
    </li>
  );
}

/** 位置条的图例：只列画出来了的部分。读屏已有整条的文字描述，图例对它隐藏。 */
function PositionLegend({ geo }: { readonly geo: BarGeometry }) {
  return (
    <ul className="posleg" aria-hidden="true">
      {geo.value === null ? null : <LegendItem kind="value" label="价值区" />}
      {geo.pocX === null ? null : <LegendItem kind="poc" label="POC" />}
      <LegendItem kind="mid" label="中轴" />
      {geo.marker === null ? null : <LegendItem kind="now" label="现价" />}
    </ul>
  );
}

export interface PositionBarProps {
  readonly box: ActiveBox;
  readonly position: BoxPosition | null;
}

/**
 * 位置条：一条横轴画出箱体（下沿 → 上沿）、箱内价值区、POC、中轴与现价。
 * 箱体两侧留白用来画探出箱外的现价；探得太远就贴边。
 */
export function PositionBar({ box, position }: PositionBarProps) {
  const geo = barGeometry(box, position, APP_CONFIG.terminal.range.overflowPct);
  const x = (pct: number): number => (pct / 100) * BAR.width;
  const bottom = BAR.top + BAR.height;
  return (
    <div className="posbox">
      <svg className="posbar" viewBox={`0 0 ${BAR.width} ${VIEW_H}`} role="img" aria-label={positionLabel(position)}>
        <rect className="posbar__track" x={0} y={BAR.top} width={BAR.width} height={BAR.height} />
        <rect className="posbar__box" x={x(geo.boxX0)} y={BAR.top} width={x(geo.boxX1 - geo.boxX0)} height={BAR.height} />
        {geo.value === null ? null : (
          <rect
            className="posbar__value"
            x={x(geo.value.x0)}
            y={BAR.top}
            width={x(geo.value.x1 - geo.value.x0)}
            height={BAR.height}
          />
        )}
        <line className="posbar__mid" x1={x(geo.midX)} x2={x(geo.midX)} y1={BAR.top} y2={bottom} />
        {geo.pocX === null ? null : (
          <line className="posbar__poc" x1={x(geo.pocX)} x2={x(geo.pocX)} y1={BAR.top - 2} y2={bottom + 2} />
        )}
        {geo.marker === null ? null : <Marker x={x(geo.marker.x)} clamped={geo.marker.clamped} />}
        <text className="posbar__edge" x={x(geo.boxX0)} y={BAR.labelY} textAnchor="middle">
          下沿 {fmtLevel(box.low)}
        </text>
        <text className="posbar__edge" x={x(geo.boxX1)} y={BAR.labelY} textAnchor="middle">
          上沿 {fmtLevel(box.high)}
        </text>
      </svg>
      <PositionLegend geo={geo} />
    </div>
  );
}

function durationLabel(stats: DurationStats, history: string): string {
  return stats.cur_h === null ? history : `已持续 ${fmtBoxHours(stats.cur_h)}；${history}`;
}

/** 持续时间对比历史分布：一条横轴画出历史最短–最长的区间、中位数与当前。 */
export function DurationCompare({ stats }: { readonly stats: DurationStats }) {
  const geo = durationGeometry(stats);
  const summary = durationSummary(stats);
  return (
    <div className="rdur">
      <div className="rdur__title">持续时间对比历史</div>
      {geo === null ? null : (
        <svg
          className="rdur__bar"
          viewBox="0 0 100 10"
          preserveAspectRatio="none"
          role="img"
          aria-label={durationLabel(stats, summary.history)}
        >
          <rect className="rdur__track" x={0} y={3} width={100} height={4} />
          <rect className="rdur__band" x={geo.band.x0} y={3} width={geo.band.x1 - geo.band.x0} height={4} />
          <line className="rdur__median" x1={geo.medianX} x2={geo.medianX} y1={1} y2={9} />
          {geo.curX === null ? null : <line className="rdur__cur" x1={geo.curX} x2={geo.curX} y1={0} y2={10} />}
        </svg>
      )}
      <p className="rdur__text">
        {summary.history}
        {summary.versus === null ? null : <span className="rdur__vs"> · 当前{summary.versus}</span>}
      </p>
      {summary.verdict === null ? null : <p className="rdur__verdict">{summary.verdict}</p>}
    </div>
  );
}

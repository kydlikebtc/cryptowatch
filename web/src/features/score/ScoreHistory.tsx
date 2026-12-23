import type { ScorePoint, ScoreRange } from "../../contract/index.ts";
import { fmtDateTime, fmtRatio } from "../../lib/format.ts";
import { fmtSigned } from "../../lib/formatMarket.ts";
import { historyChart } from "./scoreModel.ts";

const BOX = { width: 640, height: 140, padX: 4, padY: 6 };

export interface ScoreHistoryProps {
  readonly history: readonly ScorePoint[];
  readonly range: ScoreRange | null;
}

/** 近 30 日正式分数：纵轴固定 −100…100，缺格处断开。 */
export function ScoreHistory({ history, range }: ScoreHistoryProps) {
  const chart = historyChart(history, BOX);
  const first = history[0];
  const latest = history[history.length - 1];
  if (chart === null || first === undefined || latest === undefined || range === null) {
    return <p className="tone-na">近 30 日还没有正式分数。</p>;
  }
  const span = `${fmtSigned(range.min, 0)} 至 ${fmtSigned(range.max, 0)}`;
  const label = `近 30 日正式分数，${history.length} 个正式格，最低最高 ${span}，最新 ${fmtSigned(latest.score, 0)}`;
  return (
    <figure className="scorecard__chart">
      <div className="scorecard__plot">
        <svg viewBox={`0 0 ${BOX.width} ${BOX.height}`} preserveAspectRatio="none" role="img" aria-label={label}>
          <line className="scorecard__zero" x1={0} x2={BOX.width} y1={chart.zeroY} y2={chart.zeroY} />
          {chart.lines.map((path) => (
            <path key={path} className="scorecard__line" d={path} />
          ))}
          {/* 零长度的圆头线段：画布横向拉伸时仍是圆点 */}
          {[...chart.dots, chart.last].map(({ x, y }, index) => (
            <path key={`${x}:${y}:${index}`} className="scorecard__dot" d={`M${x},${y}h0`} />
          ))}
        </svg>
        <span className="scorecard__tick scorecard__tick--top num">+100</span>
        <span className="scorecard__tick scorecard__tick--mid num">0</span>
        <span className="scorecard__tick scorecard__tick--bottom num">−100</span>
      </div>
      <figcaption className="scorecard__caption">
        <span className="num">{fmtDateTime(first.ts_ms)}</span>
        <span>
          最低最高 <span className="num">{span}</span> · 第 10–90 百分位{" "}
          <span className="num">
            {fmtRatio(range.p10, 0)} 至 {fmtRatio(range.p90, 0)}
          </span>{" "}
          · {history.length} 个正式格
        </span>
        <span className="num">{fmtDateTime(latest.ts_ms)}</span>
      </figcaption>
    </figure>
  );
}

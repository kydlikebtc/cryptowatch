import type { ScorePoint, ScoreRange } from "../../contract/index.ts";
import { fmtDateTime, fmtRatio } from "../../lib/format.ts";
import { fmtSigned } from "../../lib/formatMarket.ts";
import { historyChart, spanOf } from "./scoreModel.ts";
import type { ChartPoint } from "./scoreModel.ts";

const BOX = { width: 640, height: 140, padX: 4, padY: 6 };

export interface ScoreHistoryProps {
  readonly history: readonly ScorePoint[];
  /** 事后补算的分数；与正式值分开画，不参与最低最高与分位。 */
  readonly replayed: readonly ScorePoint[];
  readonly range: ScoreRange | null;
}

interface CurveProps {
  readonly lines: readonly string[];
  readonly dots: readonly ChartPoint[];
  readonly replayed?: boolean;
}

function Curve({ lines, dots, replayed = false }: CurveProps) {
  const suffix = (base: string): string => (replayed ? `${base} ${base}--replayed` : base);
  return (
    <>
      {lines.map((path) => (
        <path key={path} className={suffix("scorecard__line")} d={path} />
      ))}
      {/* 零长度的圆头线段：画布横向拉伸时仍是圆点 */}
      {dots.map(({ x, y }, index) => (
        <path key={`${x}:${y}:${index}`} className={suffix("scorecard__dot")} d={`M${x},${y}h0`} />
      ))}
    </>
  );
}

function liveLabel(history: readonly ScorePoint[], span: string | null): string {
  const latest = history[history.length - 1];
  if (latest === undefined || span === null) return "近 30 日还没有正式分数";
  return `近 30 日正式分数，${history.length} 个正式格，最低最高 ${span}，最新 ${fmtSigned(latest.score, 0)}`;
}

/** 补算那一段的说明：拼成一个字符串再渲染，中文之间不多出空格。 */
function replayedNote(replayed: readonly ScorePoint[]): string {
  return `虚线是事后补算的 ${replayed.length} 个正式格：用这一版规则在历史数据上重算，当时并没有发布过这些分数，也不算进最低最高与百分位。`;
}

/** 近 30 日正式分数：纵轴固定 −100…100，缺格处断开；有事后补算的分数时用虚线另画。 */
export function ScoreHistory({ history, replayed, range }: ScoreHistoryProps) {
  const axis = spanOf(history, replayed);
  if (axis === null || (replayed.length === 0 && range === null)) {
    return <p className="tone-na">近 30 日还没有正式分数。</p>;
  }
  const chart = historyChart(history, BOX, axis);
  const past = historyChart(replayed, BOX, axis);
  const zeroY = (chart ?? past)?.zeroY ?? 0;
  const span = range === null ? null : `${fmtSigned(range.min, 0)} 至 ${fmtSigned(range.max, 0)}`;
  const label = [liveLabel(history, span), ...(past === null ? [] : [`另有 ${replayed.length} 个事后补算的格，用虚线画`])].join("；");
  return (
    <>
      <figure className="scorecard__chart">
        <div className="scorecard__plot">
          <svg viewBox={`0 0 ${BOX.width} ${BOX.height}`} preserveAspectRatio="none" role="img" aria-label={label}>
            <line className="scorecard__zero" x1={0} x2={BOX.width} y1={zeroY} y2={zeroY} />
            {past === null ? null : <Curve lines={past.lines} dots={past.dots} replayed />}
            {chart === null ? null : <Curve lines={chart.lines} dots={[...chart.dots, chart.last]} />}
          </svg>
          <span className="scorecard__tick scorecard__tick--top num">+100</span>
          <span className="scorecard__tick scorecard__tick--mid num">0</span>
          <span className="scorecard__tick scorecard__tick--bottom num">−100</span>
        </div>
        <figcaption className="scorecard__caption">
          <span className="num">{fmtDateTime(axis.fromMs)}</span>
          {range === null || span === null ? (
            <span>近 30 日还没有正式分数</span>
          ) : (
            <span>
              最低最高 <span className="num">{span}</span> · 第 10–90 百分位{" "}
              <span className="num">
                {fmtRatio(range.p10, 0)} 至 {fmtRatio(range.p90, 0)}
              </span>{" "}
              · {history.length} 个正式格
            </span>
          )}
          <span className="num">{fmtDateTime(axis.toMs)}</span>
        </figcaption>
      </figure>
      {past === null ? null : <p className="scorecard__hint">{replayedNote(replayed)}</p>}
    </>
  );
}

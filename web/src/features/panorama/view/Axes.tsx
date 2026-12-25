import { memo } from "react";

import type { PanoramaView } from "../../../contract/index.ts";
import { fmtTime, fmtUsdM } from "../../../lib/format.ts";
import { fmtBtc, fmtLevel } from "../../../lib/formatMarket.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import type { StageLayout } from "../geometry/layout.ts";
import { colToX, priceTicks, priceToY, timeTicks } from "../geometry/scale.ts";
import type { Rect, Span } from "../geometry/scale.ts";
import { colToMs, msToCol } from "../geometry/viewport.ts";
import { HEAT_BASIS, HEAT_NAME } from "../model/describe.ts";
import type { CellStep, HeatKind } from "../model/heat.ts";
import { cvdLane, flowLane, oiLane } from "../model/lanes.ts";
import type { LaneChart } from "../model/lanes.ts";
import { oiGap } from "../model/notes.ts";
import { columnWidthText } from "../model/summary.ts";
import type { Scene } from "./useScene.ts";

/** 坐标轴、网格线与泳道标题（SVG）。全部对读屏隐藏：图的文字替代另有一段摘要和数据表。 */

function PriceAxis({ rect, axisX, domain, right }: { rect: Rect; axisX: number; domain: Span; right: number }) {
  const ticks = priceTicks(domain, rect.height, PANORAMA_CONFIG.axis.priceGapPx);
  return (
    <g>
      {ticks.map((price) => {
        const y = Math.round(priceToY(price, domain, rect)) + 0.5;
        return (
          <g key={price}>
            <line className="pano-grid" x1={rect.x} x2={right} y1={y} y2={y} />
            <text className="pano-ax" x={axisX + 6} y={y} dominantBaseline="middle">
              {fmtLevel(price)}
            </text>
          </g>
        );
      })}
    </g>
  );
}

function dayLabel(ms: number): string {
  const date = new Date(ms);
  return `${date.getMonth() + 1}/${date.getDate()}`;
}

function TimeAxis({ layout, window, view }: { layout: StageLayout; window: Span; view: PanoramaView }) {
  const { main, time } = layout;
  const range = { lo: colToMs(window.lo, view), hi: colToMs(window.hi, view) };
  const ticks = timeTicks(range, main.width, PANORAMA_CONFIG.axis.timeGapPx, new Date(range.lo).getTimezoneOffset());
  return (
    <g>
      {ticks.map((tick) => {
        const x = Math.round(colToX(msToCol(tick.ms, view), window, main)) + 0.5;
        const anchor = x < 24 ? "start" : x > main.width - 24 ? "end" : "middle";
        return (
          <g key={tick.ms}>
            <line className="pano-grid" x1={x} x2={x} y1={main.y} y2={time.y} />
            <text className={tick.day ? "pano-ax pano-ax--day" : "pano-ax"} x={x} y={time.y + time.height * 0.68} textAnchor={anchor}>
              {tick.day ? dayLabel(tick.ms) : fmtTime(tick.ms)}
            </text>
          </g>
        );
      })}
    </g>
  );
}

function Frame({ rect }: { readonly rect: Rect }) {
  return <rect className="pano-frame" x={rect.x + 0.5} y={rect.y + 0.5} width={Math.max(0, rect.width - 1)} height={rect.height - 1} />;
}

interface LaneTextProps {
  readonly rect: Rect;
  readonly axisX: number;
  readonly title: string;
  readonly chart: LaneChart;
  readonly format: (value: number) => string;
  /** 没有数据时写在泳道中间的说明。 */
  readonly empty: string;
}

function LaneText({ rect, axisX, title, chart, format, empty }: LaneTextProps) {
  return (
    <g>
      <Frame rect={rect} />
      <text className="pano-ttl" x={rect.x + 6} y={rect.y + 13}>
        {title}
      </text>
      {chart.range === null ? (
        <text className="pano-ttl pano-ttl--na" x={rect.x + rect.width / 2} y={rect.y + rect.height / 2 + 4} textAnchor="middle">
          {empty}
        </text>
      ) : (
        <>
          <text className="pano-ax" x={axisX + 6} y={rect.y + 11}>
            {format(chart.range.hi)}
          </text>
          <text className="pano-ax" x={axisX + 6} y={rect.y + rect.height - 3}>
            {format(chart.range.lo)}
          </text>
        </>
      )}
    </g>
  );
}

/** 强平泳道的纵向范围是上下对称的：上端为空头、下端为多头的最大单列额。 */
function flowRange(chart: LaneChart): LaneChart {
  return chart.range === null ? chart : { ...chart, range: { lo: chart.range.hi, hi: chart.range.hi } };
}

function TimeLaneText({ scene, view }: { readonly scene: Scene; readonly view: PanoramaView }) {
  const { layout, window } = scene;
  if (layout.lanes === null) return null;
  const { cvd, oi, flow } = layout.lanes;
  const axisX = layout.axis.x;
  const bound = view.lanes.liq_lower_bound === true ? "，≥ 下限" : "";
  return (
    <>
      <LaneText
        rect={cvd}
        axisX={axisX}
        title="CVD 累计主动净量（BTC）"
        chart={cvdLane(view.lanes, window, cvd)}
        format={(value) => fmtBtc(value, { signed: true })}
        empty="这段时间没有主动买卖数据"
      />
      <LaneText
        rect={oi}
        axisX={axisX}
        title="三所 OI 合计（BTC，单边）"
        chart={oiLane(view.lanes, window, oi)}
        format={(value) => fmtBtc(value)}
        empty={oiGap(view)}
      />
      <LaneText
        rect={flow}
        axisX={axisX}
        title={`强平额 · 币安+Bybit（↑ 空头 ↓ 多头${bound}）`}
        chart={flowRange(flowLane(view.lanes, window, flow))}
        format={(value) => fmtUsdM(value)}
        empty="没有强平数据"
      />
    </>
  );
}

/** 主画布上方一行：当前热图层及口径、列宽、价格桶；热图过密合并后，写明一格实际有多大。 */
function mainTitle(view: PanoramaView, heat: HeatKind | null, step: CellStep): string {
  const grid = `每列 ${columnWidthText(view.col_ms)} · 价格桶 $${fmtLevel(view.bin_usd)}`;
  if (heat === null) return grid;
  const merged = step.cols > 1 || step.bins > 1 ? ` · 热图已合并为每格 ${step.cols} 列 × $${fmtLevel(view.bin_usd * step.bins)}` : "";
  return `${HEAT_NAME[heat]}（${HEAT_BASIS[heat] === "measured" ? "实测" : "推断"}） · ${grid}${merged}`;
}

export interface AxesProps {
  readonly scene: Scene;
  readonly view: PanoramaView;
  readonly heat: HeatKind | null;
  readonly step: CellStep;
}

export const Axes = memo(function Axes({ scene, view, heat, step }: AxesProps) {
  const { layout, window, domain } = scene;
  const { main, axis, profileAxis } = layout;
  const right = layout.narrow ? main.width : layout.width;
  return (
    <g aria-hidden="true">
      {domain === null ? null : <PriceAxis rect={main} axisX={axis.x} domain={domain} right={right} />}
      {domain === null || profileAxis === null ? null : (
        <PriceAxis rect={{ ...profileAxis, x: 0 }} axisX={profileAxis.x} domain={domain} right={profileAxis.x} />
      )}
      <TimeAxis layout={layout} window={window} view={view} />
      <Frame rect={main} />
      <text className="pano-ttl" x={main.x + 2} y={main.y - 7}>
        {mainTitle(view, heat, step)}
      </text>
      <TimeLaneText scene={scene} view={view} />
    </g>
  );
});

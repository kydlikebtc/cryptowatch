import { useMemo, useState } from "react";
import type { PointerEvent } from "react";

import type { LiqMap } from "../../../contract/index.ts";
import { fmtUsdM } from "../../../lib/format.ts";
import { distPct, fmtLevel, fmtSigned } from "../../../lib/formatMarket.ts";
import { CHAIN_CONFIG } from "../chainConfig.ts";
import { SIDE_TEXT } from "../text.ts";
import { barAt, liqMapChart } from "./liqMapChart.ts";
import type { LiqMapBar, LiqMapChart } from "./liqMapChart.ts";

const { box } = CHAIN_CONFIG.liqMap;
const PLOT_RIGHT = box.width - box.right;

function barText(bar: LiqMapBar, binUsd: number, price: number | null): string {
  const distance = distPct(bar.bin.px + binUsd / 2, price);
  const parts = [
    `${fmtLevel(bar.bin.px)} – ${fmtLevel(bar.bin.px + binUsd)}`,
    `${SIDE_TEXT[bar.side]}待清算 ${fmtUsdM(bar.usdM)}`,
    `${bar.bin.n} 户`,
  ];
  if (distance !== null) parts.push(`距标记价 ${fmtSigned(distance, 1)}%`);
  return parts.join(" · ");
}

function Backdrop({ chart }: { readonly chart: LiqMapChart }) {
  return (
    <>
      {chart.magnetZone === null ? null : (
        <rect
          className="lmap__zone"
          data-testid="lmap-zone"
          x={box.left}
          y={chart.magnetZone.y0}
          width={PLOT_RIGHT - box.left}
          height={chart.magnetZone.y1 - chart.magnetZone.y0}
        />
      )}
      {chart.ticks.map((tick) => (
        <g key={tick.price}>
          <line className="lmap__grid" x1={box.left} x2={PLOT_RIGHT} y1={tick.y} y2={tick.y} />
          <text className="lmap__tick" x={box.left - 5} y={tick.y + 3.5} textAnchor="end">
            {fmtLevel(tick.price)}
          </text>
        </g>
      ))}
    </>
  );
}

function Bars({ chart, active }: { readonly chart: LiqMapChart; readonly active: LiqMapBar | null }) {
  return (
    <>
      {chart.bars.map((bar) => (
        <g key={bar.bin.px} data-testid="lmap-bar">
          <rect
            className={`lmap__bar lmap__bar--${bar.side}${active?.bin.px === bar.bin.px ? " is-active" : ""}`}
            x={box.left}
            y={bar.y}
            width={bar.width}
            height={bar.height}
          />
          {bar.labelled ? (
            <text className="lmap__amt" x={box.left + bar.width + 4} y={bar.y + bar.height / 2 + 3.5}>
              {fmtUsdM(bar.usdM)}
            </text>
          ) : null}
        </g>
      ))}
    </>
  );
}

function PriceLine({ y, price }: { readonly y: number; readonly price: number }) {
  return (
    <g data-testid="lmap-price">
      <line className="lmap__price" x1={box.left} x2={PLOT_RIGHT} y1={y} y2={y} />
      <text className="lmap__pricetext" x={PLOT_RIGHT + 4} y={y + 3.5}>
        {fmtLevel(price)}
      </text>
    </g>
  );
}

/** 指针位置 → 最近的一档。触屏抬手会触发 leave，这时保留最后一次的读数。 */
function useActiveBar(chart: LiqMapChart | null) {
  const [px, setPx] = useState<number | null>(null);
  const onPoint = (event: PointerEvent<SVGSVGElement>): void => {
    const rect = event.currentTarget.getBoundingClientRect();
    if (chart === null || rect.height === 0) return;
    const y = ((event.clientY - rect.top) / rect.height) * box.height;
    setPx(barAt(chart, y)?.bin.px ?? null);
  };
  const onLeave = (event: PointerEvent<SVGSVGElement>): void => {
    if (event.pointerType !== "touch") setPx(null);
  };
  const active = px === null ? null : (chart?.bars.find((bar) => bar.bin.px === px) ?? null);
  return { active, onPoint, onLeave };
}

export interface LiqMapChartViewProps {
  readonly map: LiqMap;
  /** HL 标记价。 */
  readonly price: number | null;
}

/** 清算地图：按价位的横向条形图。价格向上为高，空头档在标记价上方、多头档在下方。 */
export function LiqMapChartView({ map, price }: LiqMapChartViewProps) {
  const chart = useMemo(() => liqMapChart(map, price, CHAIN_CONFIG.liqMap), [map, price]);
  const { active, onPoint, onLeave } = useActiveBar(chart);
  if (chart === null) {
    return <p className="tone-na">标记价 ±{map.range_pct}% 以内没有达到门槛的待清算仓位</p>;
  }
  return (
    <div className="lmap">
      <svg
        className="lmap__svg"
        viewBox={`0 0 ${box.width} ${box.height}`}
        role="img"
        aria-label={`清算地图，共 ${chart.bars.length} 个价位档；明细见旁边的密集位列表`}
        onPointerMove={onPoint}
        onPointerDown={onPoint}
        onPointerLeave={onLeave}
      >
        <Backdrop chart={chart} />
        <Bars chart={chart} active={active} />
        {chart.priceY === null || price === null ? null : <PriceLine y={chart.priceY} price={price} />}
      </svg>
      <p className="lmap__read" data-testid="lmap-read">
        {active === null ? "指向或点按图中的条，查看该档明细" : barText(active, map.bin_usd, price)}
      </p>
    </div>
  );
}

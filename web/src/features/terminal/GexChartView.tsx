import { APP_CONFIG } from "../../config.ts";
import type { GexPoint } from "../../contract/index.ts";
import { fmtLevel, fmtUsdMSigned } from "../../lib/formatMarket.ts";
import { gexChart, pickTicks } from "./chart.ts";
import type { GexChart } from "./chart.ts";

const BOX = { width: 640, height: 196, padX: 8, padY: 28 };
const AXIS_Y = BOX.height + 14;
const VIEW_H = BOX.height + 22;

/** 刻度文字居中时向两侧各占的宽度（「250K」一类四五个字符）。 */
const TICK_HALF_WIDTH = 16;

/** 贴着画布边缘的刻度改成朝图内对齐，否则半个字会被切掉。 */
function tickAnchor(cx: number): "start" | "middle" | "end" {
  if (cx < TICK_HALF_WIDTH) return "start";
  return cx > BOX.width - TICK_HALF_WIDTH ? "end" : "middle";
}

function strikeLabel(strike: number): string {
  return strike >= 1000 ? `${Math.round(strike / 100) / 10}K` : String(strike);
}

interface MarkerProps {
  readonly x: number | null;
  readonly label: string;
  readonly kind: "flip" | "price";
}

/** 竖直参考线（Gamma 翻转价 / 现价）。价位落在行权价范围之外时不画。 */
function Marker({ x, label, kind }: MarkerProps) {
  if (x === null) return null;
  const anchor = x > BOX.width - 70 ? "end" : "start";
  const dx = anchor === "end" ? -4 : 4;
  return (
    <g className={`gex__marker gex__marker--${kind}`} data-testid={`gex-marker-${kind}`}>
      <line x1={x} x2={x} y1={kind === "price" ? 14 : 0} y2={BOX.height} />
      <text x={x + dx} y={kind === "price" ? 24 : 10} textAnchor={anchor}>
        {label}
      </text>
    </g>
  );
}

function Bars({ chart }: { readonly chart: GexChart }) {
  return (
    <>
      {chart.bars.map((bar) => (
        <rect
          key={bar.strike}
          className={bar.positive ? "gex__bar gex__bar--pos" : "gex__bar gex__bar--neg"}
          x={bar.x}
          y={bar.y}
          width={bar.width}
          height={Math.max(bar.height, 0.5)}
        >
          <title>{`行权价 ${fmtLevel(bar.strike)}：${fmtUsdMSigned(bar.gexM)}`}</title>
        </rect>
      ))}
    </>
  );
}

export interface GexChartViewProps {
  readonly profile: readonly GexPoint[];
  readonly gammaFlip: number | null;
  readonly price: number | null;
}

/** 按行权价的 GEX 柱图（自绘 SVG）：正值向上、负值向下，叠加 Gamma 翻转价与现价两条参考线。 */
export function GexChartView({ profile, gammaFlip, price }: GexChartViewProps) {
  const chart = gexChart(profile, BOX);
  if (chart === null) return <p className="gex gex--empty tone-na">暂无按行权价的 GEX 数据</p>;
  const ticks = pickTicks(chart.bars.length, APP_CONFIG.terminal.gexMaxTicks);
  const label = `按行权价的 GEX 柱图，共 ${chart.bars.length} 个行权价`;
  return (
    <div className="gex">
      <svg className="gex__svg" viewBox={`0 0 ${BOX.width} ${VIEW_H}`} role="img" aria-label={label}>
        <line className="gex__zero" x1={0} x2={BOX.width} y1={chart.zeroY} y2={chart.zeroY} />
        <Bars chart={chart} />
        <Marker x={chart.xOf(gammaFlip)} label={`Flip ${fmtLevel(gammaFlip)}`} kind="flip" />
        <Marker x={chart.xOf(price)} label="现价" kind="price" />
        {ticks.map((index) => {
          const bar = chart.bars[index];
          if (!bar) return null;
          return (
            <text key={bar.strike} className="gex__tick" x={bar.cx} y={AXIS_Y} textAnchor={tickAnchor(bar.cx)}>
              {strikeLabel(bar.strike)}
            </text>
          );
        })}
      </svg>
    </div>
  );
}

import { useLivePrice } from "../../../app/hooks.ts";
import type { PanoramaView } from "../../../contract/index.ts";
import { fmtLevel } from "../../../lib/formatMarket.ts";
import { priceToY } from "../geometry/scale.ts";
import { latestPrice } from "../model/candles.ts";
import type { Scene } from "./useScene.ts";

/** 标签框高度的一半。 */
const TAG_HALF = 8;

export interface PriceLineProps {
  readonly scene: Scene;
  readonly view: PanoramaView;
}

/**
 * 现价线：随实时价移动，单独订阅价格，不带动画布重绘。
 * 没有实时价时退回快照里最近一根 K 线的价格（未收盘的那根优先）；现价在视野外时只在轴上标出方向。
 */
export function PriceLine({ scene, view }: PriceLineProps) {
  const live = useLivePrice();
  const { layout, domain } = scene;
  const price = live.price ?? latestPrice(view);
  if (price === null || domain === null) return null;
  const { main, axis } = layout;
  const outside = price > domain.hi ? "↑" : price < domain.lo ? "↓" : null;
  const y = outside === "↑" ? main.y + TAG_HALF : outside === "↓" ? main.y + main.height - TAG_HALF : priceToY(price, domain, main);
  const kind = live.price === null ? "close" : live.freshness;
  const right = layout.narrow ? main.width : layout.width;
  return (
    <g className={`pano-price pano-price--${kind}`} aria-hidden="true" data-testid="pano-price">
      {outside === null ? <line className="pano-price__line" x1={main.x} x2={right} y1={y} y2={y} /> : null}
      <rect className="pano-price__tag" x={axis.x + 1} y={y - TAG_HALF} width={axis.width - 2} height={TAG_HALF * 2} rx={2} />
      <text className="pano-price__text" x={axis.x + 5} y={y} dominantBaseline="central">
        {outside}
        {fmtLevel(price)}
        <title>{live.price === null ? "最近一根 K 线的价格（还没有实时价）" : live.freshness === "live" ? "实时现价" : "现价（延迟）"}</title>
      </text>
    </g>
  );
}

import { useLayoutEffect, useMemo } from "react";

import { useLivePrice } from "../../../app/hooks.ts";
import type { PanoramaView } from "../../../contract/index.ts";
import { liveMark } from "../model/candles.ts";
import { extendTail } from "../model/live.ts";
import { drawLiveCandle } from "../paint/layers.ts";
import type { LayerPaint } from "../paint/surface.ts";
import { usePaint } from "./useLayers.ts";
import type { CanvasRef } from "./useLayers.ts";
import { useLiveCandle } from "./useLiveCandle.ts";
import type { Scene } from "./useScene.ts";
import type { StageHandle } from "./useStage.ts";

export interface LiveCandleProps {
  readonly canvas: CanvasRef;
  readonly stage: StageHandle;
  readonly scene: Scene;
  readonly view: PanoramaView;
  readonly asOfMs: number;
  /** K 线图层是否打开。 */
  readonly on: boolean;
  /** 热图开着时 K 线一律用文字色。 */
  readonly neutral: boolean;
}

/**
 * 最右侧未收盘的 K 线：单独订阅实时价，每次只清空、只重画它那一列。
 * 只收「实时」的价：价格延迟就停在最后一次的样子；回放时价格来自快照、不算实时，按快照原样显示。
 * 不产生 DOM；要排在画布图层之后渲染，这样整张清空、K 线层重画都在它之前执行。
 */
export function LiveCandle({ canvas, stage, scene, view, asOfMs, on, neutral }: LiveCandleProps) {
  const { price, tsMs, freshness } = useLivePrice();
  const { tail } = stage;
  useLayoutEffect(() => {
    if (freshness !== "live" || price === null || tsMs === null) return;
    tail.setState((current) => extendTail(current, { price, tsMs }));
  }, [tail, price, tsMs, freshness]);
  const candle = useLiveCandle(stage, view, asOfMs);
  const { layout, window, domain, palette, dpr } = scene;
  const layer = useMemo((): LayerPaint | null => {
    if (!on || candle === null || domain === null) return null;
    const placed = liveMark(candle, view, { window, domain, rect: layout.main });
    if (placed === null) return null;
    return { id: "live", region: placed.region, draw: (ctx) => { drawLiveCandle(ctx, placed.mark, palette, neutral); } };
  }, [on, candle, view, layout, window, domain, palette, neutral]);
  usePaint(canvas, dpr, layer);
  return null;
}

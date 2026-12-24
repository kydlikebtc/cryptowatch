import { useLayoutEffect, useMemo } from "react";
import type { RefObject } from "react";

import type { PanoramaView } from "../../../contract/index.ts";
import { PANORAMA_CONFIG } from "../config.ts";
import { halves } from "../geometry/layout.ts";
import { colToX } from "../geometry/scale.ts";
import { msToCol } from "../geometry/viewport.ts";
import { candleMarks } from "../model/candles.ts";
import { UNMERGED, bubbles, cellStep, drawnHeat, heatRects } from "../model/heat.ts";
import type { DrawnHeat, HeatModel } from "../model/heat.ts";
import { cvdLane, flowLane, oiLane } from "../model/lanes.ts";
import type { Overlays } from "../model/notes.ts";
import { batchZones, costBandBars, liqEstBars, liqMapBars } from "../model/profile.ts";
import {
  drawBatchZones,
  drawBubbles,
  drawCandles,
  drawGap,
  drawHatchedBars,
  drawHeat,
  drawLane,
  drawSolidBars,
} from "../paint/layers.ts";
import { contextOf, paintLayer } from "../paint/surface.ts";
import type { LayerPaint } from "../paint/surface.ts";
import type { PanoramaPrefs } from "../prefs.ts";
import type { Scene } from "./useScene.ts";

export type CanvasRef = RefObject<HTMLCanvasElement | null>;

/**
 * 各图层的重绘。每层各自依赖自己的输入：换了数据、视口、主题才重画那一层。
 * 视口与光标的变化已由控制器按帧合并，所以这里直接在提交后同步落笔，画布与 SVG 同帧更新。
 */

const NO_OFFSET_REGION = { x: 0, y: 0, width: 0, height: 0 };

/** 图层变了才落笔；layer 为 null 表示这一层现在没有东西可画。 */
export function usePaint(ref: CanvasRef, dpr: number, layer: LayerPaint | null): void {
  useLayoutEffect(() => {
    if (layer !== null) paintLayer(ref.current, dpr, layer);
  }, [ref, dpr, layer]);
}

/** 分区变了先整张清空：旧分区的内容可能落在新分区的空白处，单层重绘清不到。 */
export function useClearOnLayout(refs: readonly CanvasRef[], scene: Scene): void {
  const { layout, dpr } = scene;
  useLayoutEffect(() => {
    for (const ref of refs) {
      const ctx = contextOf(ref.current);
      if (ctx === null) continue;
      ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
      ctx.clearRect(0, 0, layout.width, layout.height);
    }
  }, [refs, layout, dpr]);
}

/** 按当前缩放把过密的单元合并好：画布、标题、图例与明细都用这一份，几处说的是同一格。 */
export function useDrawnHeat(scene: Scene, view: PanoramaView, heat: HeatModel): DrawnHeat {
  const { layout, window, domain } = scene;
  const { cols, bins } = domain === null ? UNMERGED : cellStep(window, domain, layout.main, view.bin_usd);
  return useMemo(() => drawnHeat(heat, { cols, bins }, view.bin_usd), [heat, cols, bins, view.bin_usd]);
}

export function useHeatLayer(ref: CanvasRef, scene: Scene, view: PanoramaView, heat: DrawnHeat): void {
  const { layout, window, domain, palette } = scene;
  const layer = useMemo((): LayerPaint => {
    const rect = layout.main;
    const { kind, cells, ref: full, step } = heat;
    if (kind === null || cells === null || domain === null) return { id: "heat", region: rect, draw: () => undefined };
    const geo = { window, domain, rect, binUsd: view.bin_usd, step };
    if (kind !== "big") {
      const rects = heatRects(cells, kind, full, geo);
      return { id: "heat", region: rect, draw: (ctx) => { drawHeat(ctx, rects, palette); } };
    }
    const list = bubbles(cells, full, geo);
    const since = colToX(msToCol(view.big?.since_ms ?? view.start_ms, view), window, rect);
    const gap = { ...rect, width: Math.min(rect.width, since - rect.x) };
    return {
      id: "heat",
      region: rect,
      draw: (ctx) => {
        drawGap(ctx, gap, palette);
        drawBubbles(ctx, list, palette);
      },
    };
  }, [layout, window, domain, palette, view, heat]);
  usePaint(ref, scene.dpr, layer);
}

export function useCandleLayer(ref: CanvasRef, scene: Scene, view: PanoramaView, on: boolean, neutral: boolean): void {
  const { layout, window, domain, palette } = scene;
  const layer = useMemo((): LayerPaint => {
    const marks = on && domain !== null ? candleMarks(view, { window, domain, rect: layout.main }) : [];
    return {
      id: "candles",
      region: layout.main,
      draw: (ctx) => { drawCandles(ctx, marks, palette, neutral); },
    };
  }, [layout, window, domain, palette, view, on, neutral]);
  usePaint(ref, scene.dpr, layer);
}

/** 右侧清算带：左半 HL 清算地图（实心），右半清算估算带（斜纹）。 */
export function useLiqLayer(ref: CanvasRef, scene: Scene, overlays: Overlays, prefs: PanoramaPrefs): void {
  const { layout, domain, palette } = scene;
  const map = overlays.hl.payload?.liq_map ?? null;
  const profile = overlays.liqEst.payload?.profiles.find((row) => row.id === prefs.liqProfile) ?? null;
  const layer = useMemo((): LayerPaint => {
    const region = layout.liq ?? NO_OFFSET_REGION;
    if (layout.liq === null || domain === null) return { id: "liq", region, draw: () => undefined };
    const [left, right] = halves(region, PANORAMA_CONFIG.layout.laneGap);
    const solid = map === null ? [] : liqMapBars(map, domain, left).bars;
    const hatched = profile === null ? [] : liqEstBars(profile, domain, right);
    return {
      id: "liq",
      region,
      draw: (ctx) => {
        drawSolidBars(ctx, solid, palette);
        drawHatchedBars(ctx, hatched, right, palette);
      },
    };
  }, [layout, domain, palette, map, profile]);
  usePaint(ref, scene.dpr, layer);
}

/** 右侧持仓带：左半 HL 成本带（多空对开），右半 CEX 批次成本区（虚线框）。 */
export function usePositionLayer(ref: CanvasRef, scene: Scene, overlays: Overlays): void {
  const { layout, domain, palette } = scene;
  const bands = overlays.hl.payload?.cost_bands ?? null;
  const cex = overlays.cex.payload;
  const layer = useMemo((): LayerPaint => {
    const region = layout.pos ?? NO_OFFSET_REGION;
    if (layout.pos === null || domain === null) return { id: "positions", region, draw: () => undefined };
    const [left, right] = halves(region, PANORAMA_CONFIG.layout.laneGap);
    const bars = bands === null ? [] : costBandBars(bands, domain, left).bars;
    const zones = cex === null ? [] : batchZones(cex, domain, right);
    return {
      id: "positions",
      region,
      draw: (ctx) => {
        drawSolidBars(ctx, bars, palette);
        drawBatchZones(ctx, zones, palette);
      },
    };
  }, [layout, domain, palette, bands, cex]);
  usePaint(ref, scene.dpr, layer);
}

export function useTimeLanes(ref: CanvasRef, scene: Scene, view: PanoramaView): void {
  const { layout, window, palette } = scene;
  const layer = useMemo((): LayerPaint => {
    const rects = layout.lanes;
    if (rects === null) return { id: "lanes", region: NO_OFFSET_REGION, draw: () => undefined };
    const { cvd, oi, flow } = rects;
    const charts = [
      { rect: cvd, chart: cvdLane(view.lanes, window, cvd), stroke: palette.text },
      { rect: oi, chart: oiLane(view.lanes, window, oi), stroke: palette.info },
      { rect: flow, chart: flowLane(view.lanes, window, flow), stroke: palette.text },
    ];
    return {
      id: "lanes",
      region: { ...cvd, height: flow.y + flow.height - cvd.y },
      draw: (ctx) => {
        for (const { rect, chart, stroke } of charts) drawLane(ctx, chart, rect, palette, stroke);
      },
    };
  }, [layout, window, palette, view]);
  usePaint(ref, scene.dpr, layer);
}

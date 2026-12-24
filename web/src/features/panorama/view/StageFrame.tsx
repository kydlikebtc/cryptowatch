import { useLayoutEffect, useMemo, useRef } from "react";

import type { PanoramaView } from "../../../contract/index.ts";
import type { DrawnHeat, HeatModel } from "../model/heat.ts";
import { heatGap } from "../model/notes.ts";
import type { Overlays } from "../model/notes.ts";
import { placeLines, placeMarkers } from "../model/structures.ts";
import type { StructureSet } from "../model/structures.ts";
import type { PanoramaPrefs } from "../prefs.ts";
import { Axes } from "./Axes.tsx";
import { CursorAnnouncer, CursorLayer } from "./CursorLayer.tsx";
import { EntryLines } from "./EntryLines.tsx";
import { LiveCandle } from "./LiveCandle.tsx";
import { PriceLine } from "./PriceLine.tsx";
import { ProfileText } from "./ProfileText.tsx";
import { RangeBoxes } from "./RangeBoxes.tsx";
import { Structures } from "./Structures.tsx";
import {
  useCandleLayer,
  useClearOnLayout,
  useDrawnHeat,
  useHeatLayer,
  useLiqLayer,
  usePositionLayer,
  useTimeLanes,
} from "./useLayers.ts";
import type { CanvasRef } from "./useLayers.ts";
import { useScene } from "./useScene.ts";
import type { Scene } from "./useScene.ts";
import { useStageEvents, useStageKeys } from "./useStage.ts";
import type { StageHandle } from "./useStage.ts";

export interface StageProps {
  readonly view: PanoramaView;
  /** 快照时刻：之后的实时价才用来推未收盘的那一根。 */
  readonly asOfMs: number;
  readonly heat: HeatModel;
  readonly structures: StructureSet;
  readonly overlays: Overlays;
  readonly prefs: PanoramaPrefs;
  readonly stage: StageHandle;
  /** 图的名称与文字描述所在元素的 id。 */
  readonly label: string;
  readonly describedBy: string;
}

interface CanvasLayersProps extends Pick<StageProps, "view" | "overlays" | "prefs"> {
  readonly backRef: CanvasRef;
  readonly frontRef: CanvasRef;
  readonly scene: Scene;
  readonly heat: DrawnHeat;
}

/**
 * 两张位图：下层只画热图，上层画 K 线与各泳道；收到新数据只重画变化的那一层。
 * 独立成组件是为了定死先后：子组件的绘制先于父组件，未收盘的 K 线要排在它后面当兄弟，才不会被它清掉。
 */
function CanvasLayers({ backRef, frontRef, scene, view, overlays, prefs, heat }: CanvasLayersProps) {
  const refs = useMemo(() => [backRef, frontRef], [backRef, frontRef]);
  useClearOnLayout(refs, scene);
  useHeatLayer(backRef, scene, view, heat);
  useCandleLayer(frontRef, scene, view, prefs.layers.candles, isHeatDrawn(heat));
  useLiqLayer(frontRef, scene, overlays, prefs);
  usePositionLayer(frontRef, scene, overlays);
  useTimeLanes(frontRef, scene, view);
  const { layout, dpr } = scene;
  const bitmap = { width: Math.round(layout.width * dpr), height: Math.round(layout.height * dpr) };
  return (
    <>
      <canvas ref={backRef} className="pano-canvas" aria-hidden="true" {...bitmap} />
      <canvas ref={frontRef} className="pano-canvas" aria-hidden="true" {...bitmap} />
    </>
  );
}

/** 热图占用了涨跌色，K 线要改用文字色。 */
function isHeatDrawn(heat: DrawnHeat): boolean {
  return heat.kind !== null && heat.cells !== null;
}

/** 视野内的结构线与标记；图层关掉时为空。 */
function useMarks(scene: Scene, { view, structures, prefs }: StageProps) {
  const { layout, window, domain } = scene;
  const { lines: linesOn, markers: markersOn } = prefs.layers;
  const off = useMemo(() => new Set(prefs.offCats), [prefs.offCats]);
  const rect = layout.main;
  const lines = useMemo(
    () => (domain === null || !linesOn ? [] : placeLines({ items: structures.upcoming, off, domain, rect }).lines),
    [structures, off, domain, rect, linesOn],
  );
  const markers = useMemo(
    () =>
      domain === null || !markersOn ? [] : placeMarkers({ items: structures.past, off, domain, rect, window, view }),
    [structures, off, domain, rect, window, view, markersOn],
  );
  return { lines, markers };
}

/** 画在主画布中间的说明：没有 K 线，或选中的热图层在这个视图没有数据。 */
function StageNotice({ scene, view, heat }: { scene: Scene; view: PanoramaView; heat: HeatModel }) {
  const text = scene.domain === null ? "这个视图没有 K 线数据" : heatGap(view, heat.kind);
  if (text === null) return null;
  const { main } = scene.layout;
  return (
    <text className="pano-notice" x={main.x + main.width / 2} y={main.y + main.height - 14} textAnchor="middle">
      {text}
    </text>
  );
}

/** 把实际画出来的热图告诉画布外面的图例；画布撤掉时一并撤掉。 */
function usePublishDrawn({ drawn }: StageHandle, heat: DrawnHeat): void {
  useLayoutEffect(() => {
    drawn.setState(() => heat);
    return () => {
      drawn.setState(() => null);
    };
  }, [drawn, heat]);
}

type CanvasStackProps = Pick<StageProps, "view" | "asOfMs" | "overlays" | "prefs" | "stage"> & {
  readonly scene: Scene;
  readonly heat: DrawnHeat;
};

/** 全部画在位图上的东西；顺序见 `CanvasLayers`。 */
function CanvasStack({ stage, asOfMs, ...layers }: CanvasStackProps) {
  const backRef = useRef<HTMLCanvasElement>(null);
  const frontRef = useRef<HTMLCanvasElement>(null);
  const { scene, view, prefs, heat } = layers;
  return (
    <>
      <CanvasLayers backRef={backRef} frontRef={frontRef} {...layers} />
      <LiveCandle
        canvas={frontRef}
        stage={stage}
        scene={scene}
        view={view}
        asOfMs={asOfMs}
        on={prefs.layers.candles}
        neutral={isHeatDrawn(heat)}
      />
    </>
  );
}

/** 宽度已知后的画布本体。 */
export function StageFrame(props: StageProps & { readonly width: number }) {
  const { width, view, asOfMs, overlays, prefs, stage, label, describedBy } = props;
  const scene = useScene({ width, view, prefs, stage });
  const heat = useDrawnHeat(scene, view, props.heat);
  usePublishDrawn(stage, heat);
  const { lines, markers } = useMarks(scene, props);
  const attach = useStageEvents(stage.controller);
  const onKeyDown = useStageKeys(stage.controller);
  const { layout } = scene;
  const cursorProps = { stage, scene, view, asOfMs, heat, overlays, prefs, lines, markers };
  return (
    <div
      ref={attach}
      className="pano-frame-box"
      role="application"
      aria-label={label}
      aria-describedby={describedBy}
      tabIndex={0}
      onKeyDown={onKeyDown}
    >
      <CanvasStack stage={stage} scene={scene} view={view} asOfMs={asOfMs} overlays={overlays} prefs={prefs} heat={heat} />
      <svg className="pano-svg" width={layout.width} height={layout.height} data-testid="pano-svg">
        <Axes scene={scene} view={view} heat={heat.kind} step={heat.step} />
        <ProfileText scene={scene} overlays={overlays} prefs={prefs} />
        <RangeBoxes block={overlays.range.payload} mode={prefs.rangeBox} scene={scene} view={view} />
        <Structures main={layout.main} lines={lines} markers={markers} />
        {prefs.layers.entry ? <EntryLines stats={view.hl_entry} domain={scene.domain} main={layout.main} /> : null}
        {prefs.layers.price ? <PriceLine scene={scene} view={view} /> : null}
        <StageNotice scene={scene} view={view} heat={heat} />
        <CursorLayer {...cursorProps} />
      </svg>
      <CursorAnnouncer {...cursorProps} />
    </div>
  );
}

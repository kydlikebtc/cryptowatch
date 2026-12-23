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
import { PriceLine } from "./PriceLine.tsx";
import { ProfileText } from "./ProfileText.tsx";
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
import { useScene } from "./useScene.ts";
import type { Scene } from "./useScene.ts";
import { useStageEvents, useStageKeys } from "./useStage.ts";
import type { StageHandle } from "./useStage.ts";

export interface StageProps {
  readonly view: PanoramaView;
  readonly heat: HeatModel;
  readonly structures: StructureSet;
  readonly overlays: Overlays;
  readonly prefs: PanoramaPrefs;
  readonly stage: StageHandle;
  /** 图的名称与文字描述所在元素的 id。 */
  readonly label: string;
  readonly describedBy: string;
}

/** 两张位图：下层只画热图，上层画 K 线与各泳道；收到新数据只重画变化的那一层。 */
function useCanvases(scene: Scene, props: StageProps, heat: DrawnHeat) {
  const backRef = useRef<HTMLCanvasElement>(null);
  const frontRef = useRef<HTMLCanvasElement>(null);
  const refs = useMemo(() => [backRef, frontRef], []);
  const { view, overlays, prefs } = props;
  const heatOn = heat.kind !== null && heat.cells !== null;
  useClearOnLayout(refs, scene);
  useHeatLayer(backRef, scene, view, heat);
  useCandleLayer(frontRef, scene, view, prefs.layers.candles, heatOn);
  useLiqLayer(frontRef, scene, overlays, prefs);
  usePositionLayer(frontRef, scene, overlays);
  useTimeLanes(frontRef, scene, view);
  return { backRef, frontRef };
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

/** 宽度已知后的画布本体。 */
export function StageFrame(props: StageProps & { readonly width: number }) {
  const { width, view, overlays, prefs, stage, label, describedBy } = props;
  const scene = useScene({ width, view, prefs, stage });
  const heat = useDrawnHeat(scene, view, props.heat);
  usePublishDrawn(stage, heat);
  const { backRef, frontRef } = useCanvases(scene, props, heat);
  const { lines, markers } = useMarks(scene, props);
  const attach = useStageEvents(stage.controller);
  const onKeyDown = useStageKeys(stage.controller);
  const { layout, dpr } = scene;
  const bitmap = { width: Math.round(layout.width * dpr), height: Math.round(layout.height * dpr) };
  const cursorProps = { stage, scene, view, heat, overlays, prefs, lines, markers };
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
      <canvas ref={backRef} className="pano-canvas" aria-hidden="true" {...bitmap} />
      <canvas ref={frontRef} className="pano-canvas" aria-hidden="true" {...bitmap} />
      <svg className="pano-svg" width={layout.width} height={layout.height} data-testid="pano-svg">
        <Axes scene={scene} view={view} heat={heat.kind} step={heat.step} />
        <ProfileText scene={scene} overlays={overlays} prefs={prefs} />
        <Structures main={layout.main} lines={lines} markers={markers} />
        {prefs.layers.price ? <PriceLine scene={scene} view={view} /> : null}
        <StageNotice scene={scene} view={view} heat={heat} />
        <CursorLayer {...cursorProps} />
      </svg>
      <CursorAnnouncer {...cursorProps} />
    </div>
  );
}

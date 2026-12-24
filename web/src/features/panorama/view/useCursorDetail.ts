import { useSyncExternalStore } from "react";

import type { Candle, PanoramaView } from "../../../contract/index.ts";
import { hitMarks } from "../model/cursor.ts";
import type { Cursor } from "../model/cursor.ts";
import { describeCursor } from "../model/describe.ts";
import type { DetailSection } from "../model/describe.ts";
import type { DrawnHeat } from "../model/heat.ts";
import type { Overlays } from "../model/notes.ts";
import type { PlacedLine, PlacedMarker } from "../model/structures.ts";
import type { PanoramaPrefs } from "../prefs.ts";
import type { Scene } from "./useScene.ts";
import type { StageHandle } from "./useStage.ts";

export interface CursorDataProps {
  readonly stage: StageHandle;
  readonly scene: Scene;
  readonly view: PanoramaView;
  /** 快照时刻。 */
  readonly asOfMs: number;
  readonly heat: DrawnHeat;
  readonly overlays: Overlays;
  readonly prefs: PanoramaPrefs;
  readonly lines: readonly PlacedLine[];
  readonly markers: readonly PlacedMarker[];
}

/** 光标处的明细；没有光标或没有价格轴时为空。live 为未收盘的那一根，叠不叠实时价由调用方定。 */
export function useCursorDetail(props: CursorDataProps, live: Candle | null): { cursor: Cursor | null; sections: readonly DetailSection[] } {
  const { stage, scene, view, heat, overlays, prefs, lines, markers } = props;
  const cursor = useSyncExternalStore(stage.cursor.subscribe, stage.cursor.getState);
  const { domain } = scene;
  if (cursor === null || domain === null) return { cursor: null, sections: [] };
  const sections = describeCursor({
    cursor,
    view,
    heat: heat.kind,
    cells: heat.cells,
    step: heat.step,
    hits: hitMarks({ cursor, domain, main: scene.layout.main, binUsd: view.bin_usd, lines, markers }),
    hl: overlays.hl.payload,
    liqEst: overlays.liqEst.payload,
    liqProfile: prefs.liqProfile,
    cex: overlays.cex.payload,
    live,
  });
  return { cursor, sections };
}

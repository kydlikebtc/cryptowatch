import { useMemo, useSyncExternalStore } from "react";

import type { Candle, PanoramaView } from "../../../contract/index.ts";
import { createLiveReader, liveBase } from "../model/live.ts";
import type { StageHandle } from "./useStage.ts";

/** 未收盘的那一根，已叠上收到的实时价；画布与明细框的数来自同一处。没有为 null。 */
export function useLiveCandle(stage: StageHandle, view: PanoramaView, asOfMs: number): Candle | null {
  const { tail } = stage;
  const read = useMemo(() => createLiveReader(liveBase(view, asOfMs), tail.getState), [tail, view, asOfMs]);
  return useSyncExternalStore(tail.subscribe, read);
}

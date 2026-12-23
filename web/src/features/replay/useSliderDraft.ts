import { useEffect, useRef, useState } from "react";

/** 停手多久才真的换时刻：拖动、连点途中经过的时刻不必各取一遍。 */
const SETTLE_MS = 250;

export interface SliderDraft {
  /** 滑块当前应显示的时刻：还没停手时是要去的时刻，否则就是正在看的时刻。 */
  readonly shownMs: number;
  /** 想去某个时刻（拖动、点前后一格都走这里）：停手之后才真的过去。 */
  readonly aim: (ms: number) => void;
}

export function useSliderDraft(atMs: number, commit: (ms: number) => void): SliderDraft {
  const [draftMs, setDraftMs] = useState<number | null>(null);
  const [seenAtMs, setSeenAtMs] = useState(atMs);
  const timer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(
    () => () => {
      clearTimeout(timer.current);
    },
    [],
  );

  // 要去的时刻已经生效：之后改由外部的时刻说了算（浏览器后退也能带着滑块走）。
  if (seenAtMs !== atMs) {
    setSeenAtMs(atMs);
    if (draftMs === atMs) setDraftMs(null);
  }

  return {
    shownMs: draftMs ?? atMs,
    aim: (ms) => {
      clearTimeout(timer.current);
      setDraftMs(ms);
      timer.current = setTimeout(() => {
        // 走了一圈又回到原处：时刻不会变，上面那条清理等不到，这里直接收尾。
        if (ms === atMs) setDraftMs(null);
        else commit(ms);
      }, SETTLE_MS);
    },
  };
}

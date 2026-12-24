import { PANORAMA_VIEW_IDS } from "../../contract/index.ts";
import type { PanoramaViewId } from "../../contract/index.ts";
import { PANORAMA_CONFIG } from "./config.ts";

/** 相邻的更长周期；已经是最长的为 null。 */
export function widerView(id: PanoramaViewId): PanoramaViewId | null {
  return PANORAMA_VIEW_IDS[PANORAMA_VIEW_IDS.indexOf(id) + 1] ?? null;
}

/** 一次往外滚的结果：hold = 记下了，还不够次数；switch = 该换周期了。 */
export type WidenStep = "hold" | "switch";

export interface WidenCounter {
  /** 时间轴已经缩到头、还在往外滚 deltaPx 像素。 */
  readonly push: (deltaPx: number, atMs: number) => WidenStep;
  /** 期间有别的操作：重新数。 */
  readonly reset: () => void;
}

interface Count {
  readonly notches: number;
  readonly px: number;
  readonly lastMs: number;
  /** 刚换过周期：停下来之前的滚动都不算数。 */
  readonly resting: boolean;
}

const ZERO: Count = { notches: 0, px: 0, lastMs: Number.NEGATIVE_INFINITY, resting: false };

/**
 * 数「连滚几次」。鼠标滚一格是一次；触控板按累计位移折算，单个事件最多算一次，
 * 换过周期后要停一下才接着数，所以一次滑动至多换一档。
 */
export function createWidenCounter(): WidenCounter {
  const { widenNotches, widenNotchPx, widenIdleMs, widenRestMs } = PANORAMA_CONFIG.zoom;
  let count = ZERO;
  return {
    push: (deltaPx, atMs) => {
      const pause = atMs - count.lastMs;
      if (count.resting && pause < widenRestMs) {
        count = { ...count, lastMs: atMs };
        return "hold";
      }
      const from = count.resting || pause > widenIdleMs ? ZERO : count;
      const px = from.px + Math.min(deltaPx, widenNotchPx);
      const hit = px >= widenNotchPx;
      count = { notches: from.notches + (hit ? 1 : 0), px: hit ? px - widenNotchPx : px, lastMs: atMs, resting: false };
      if (count.notches < widenNotches) return "hold";
      count = { ...ZERO, lastMs: atMs, resting: true };
      return "switch";
    },
    reset: () => {
      // 换周期本身会触发一次重置；停顿的要求要留着，否则惯性会接着数。
      if (!count.resting) count = ZERO;
    },
  };
}

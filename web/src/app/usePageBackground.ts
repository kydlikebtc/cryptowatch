import { useEffect, useState, useSyncExternalStore } from "react";

import { APP_CONFIG } from "../config.ts";
import { createLogger } from "../lib/logger.ts";
import { createStore } from "../lib/store.ts";
import type { Store } from "../lib/store.ts";

const log = createLogger("app.background");

export interface PageBackground {
  /** 页面隐藏满 backgroundAfterMs；一回到前台立刻变回 false。 */
  readonly background: boolean;
  /** 第几次从休眠里醒来：每加一，手上的数据就都有一段时间没在取，要重新对账。 */
  readonly wakes: number;
}

/**
 * 盯着页面进出后台；返回停止函数。
 * 隐藏期间每隔 backgroundAfterMs 记一拍。电脑合盖休眠时定时器也停着，醒来一比就知道中间停过：
 * 该进后台却还没轮到那一拍，或者离上一拍太久（浏览器对后台定时器的限速最多拖到两倍）。
 */
function watchBackground(store: Store<PageBackground>): () => void {
  const { backgroundAfterMs, suspendedAfterMs } = APP_CONFIG.sync;
  let timer: ReturnType<typeof setInterval> | null = null;
  let beatMs = Date.now();

  const beat = (background: boolean): void => {
    const gapMs = Date.now() - beatMs;
    beatMs = Date.now();
    const missedFirst = !background && !store.getState().background && gapMs >= backgroundAfterMs;
    const woke = missedFirst || gapMs >= suspendedAfterMs;
    if (!woke && store.getState().background === background) return;
    log.info("background.changed", { background, woke, gapMs });
    store.setState(({ wakes }) => ({ background, wakes: woke ? wakes + 1 : wakes }));
  };
  const stop = (): void => {
    if (timer !== null) clearInterval(timer);
    timer = null;
  };
  const onChange = (): void => {
    const wasHidden = timer !== null;
    stop();
    if (document.visibilityState !== "hidden") {
      if (wasHidden) beat(false);
      return;
    }
    beatMs = Date.now();
    timer = setInterval(() => {
      beat(true);
    }, backgroundAfterMs);
  };

  onChange();
  document.addEventListener("visibilitychange", onChange);
  return () => {
    stop();
    document.removeEventListener("visibilitychange", onChange);
  };
}

/**
 * 页面在不在后台、从休眠里醒来过几次。
 * 状态放在 store 里：回来的那一刻同步重渲染，屏幕上不会先闪一下停更期间的「数据过期」。
 */
export function usePageBackground(): PageBackground {
  const [store] = useState(() => createStore<PageBackground>({ background: false, wakes: 0 }));
  useEffect(() => watchBackground(store), [store]);
  return useSyncExternalStore(store.subscribe, store.getState);
}

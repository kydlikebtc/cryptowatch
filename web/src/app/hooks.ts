import { useEffect, useState, useSyncExternalStore } from "react";

import type { BlockName } from "../contract/index.ts";
import { APP_CONFIG } from "../config.ts";
import type { BlockState, BlocksState } from "../data/blockStore.ts";
import { priceFreshness } from "../data/price.ts";
import type { PriceFreshness } from "../data/price.ts";
import type { StreamStatus } from "../data/stream.ts";
import { useServices } from "./servicesContext.ts";

/** 订阅某个数据块的状态。 */
export function useBlock<N extends BlockName>(name: N): BlockState<N> {
  const { blockStore } = useServices();
  return useSyncExternalStore(
    blockStore.subscribe,
    () => blockStore.getState()[name] as BlockState<N>,
  );
}

/** 订阅全部数据块的状态（需要跨块汇总时用；单张卡片请用 useBlock）。 */
export function useBlocks(): BlocksState {
  const { blockStore } = useServices();
  return useSyncExternalStore(blockStore.subscribe, blockStore.getState);
}

export function useLiveStatus(): StreamStatus {
  const { liveStore } = useServices();
  return useSyncExternalStore(liveStore.subscribe, liveStore.getState);
}

/**
 * 每隔 tickMs 更新一次的「当前时间」，用来计算数据年龄。
 * 时钟本身被换掉时（进入 / 退出回放、换回放时刻）立刻改读新时钟：等下一拍的话，
 * 这段时间里会拿旧时刻去算新数据的年龄，整页误报「数据过期」。
 */
export function useNow(tickMs: number): number {
  const { nowMs } = useServices();
  const [reading, setReading] = useState(() => ({ nowMs, at: nowMs() }));
  useEffect(() => {
    const timer = setInterval(() => {
      setReading({ nowMs, at: nowMs() });
    }, tickMs);
    return () => {
      clearInterval(timer);
    };
  }, [nowMs, tickMs]);
  if (reading.nowMs === nowMs) return reading.at;
  const fresh = { nowMs, at: nowMs() };
  setReading(fresh);
  return fresh.at;
}

export interface LivePrice {
  /** 最新实时价；还没收到过为 null。 */
  readonly price: number | null;
  readonly tsMs: number | null;
  readonly freshness: PriceFreshness;
}

/**
 * 订阅实时价。挂载期间登记为价格使用者（没有使用者时兜底轮询不会发请求），
 * 并按 tickMs 重新判断「价格延迟」。
 */
export function useLivePrice(): LivePrice {
  const { priceStore, priceFeed } = useServices();
  const state = useSyncExternalStore(priceStore.subscribe, priceStore.getState);
  const { staleMs, tickMs } = APP_CONFIG.terminal.price;
  const nowMs = useNow(tickMs);
  useEffect(() => priceFeed.retain(), [priceFeed]);
  // 新价刚到时 nowMs 还是上一拍的值，取两者较大的，避免把刚到的价判成「来自未来」。
  const at = Math.max(nowMs, state.receivedAtMs ?? 0);
  const freshness = priceFreshness(state, at, {
    staleMs,
    clockToleranceMs: APP_CONFIG.clock.toleranceMs,
  });
  return { price: state.tick?.price ?? null, tsMs: state.tick?.ts_ms ?? null, freshness };
}

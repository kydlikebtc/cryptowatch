import { useEffect, useMemo, useRef, useState, useSyncExternalStore } from "react";

import { useServices } from "../../../app/servicesContext.ts";
import { APP_CONFIG } from "../../../config.ts";
import type { SentinelEvent } from "../../../contract/index.ts";
import type { BlockStore } from "../../../data/blockStore.ts";
import { createLogger } from "../../../lib/logger.ts";
import { createStore } from "../../../lib/store.ts";
import type { Store } from "../../../lib/store.ts";
import { EMPTY_TRACK, expireFresh, nextExpiry, trackEvents } from "./sentinelModel.ts";
import type { TrackState } from "./sentinelModel.ts";

const log = createLogger("sentinels.watch");

/** 发哨兵事件的两个块：行情侧与链上侧。 */
export type SentinelBlockName = "sentinels" | "chain_sentinels";

export interface WatchDeps {
  /** 盯哪个块，默认行情侧。每个块各自建基线：一侧晚到时，它带来的历史事件不会被当成新的。 */
  readonly block?: SentinelBlockName;
  readonly blockStore: BlockStore;
  readonly nowMs: () => number;
  readonly track: Store<TrackState>;
  readonly onFresh: (fresh: readonly SentinelEvent[]) => void;
}

/** 用一轮新数据推进「见过哪些 / 哪些在高亮」；有新事件时回调一次并返回 true。 */
function advance({ block, nowMs, track, onFresh }: WatchDeps, events: readonly SentinelEvent[]): boolean {
  const before = track.getState();
  const step = trackEvents(before, events, nowMs(), APP_CONFIG.terminal.sentinels);
  track.setState(() => step.state);
  const unseen = before.seen === null ? 0 : (step.state.seen?.size ?? 0) - before.seen.size;
  if (unseen > step.fresh.length) {
    // 没见过但发生已久：补算 / 重建带出来的历史事件，只记为见过。
    log.info("sentinel.aged_ignored", { block, count: unseen - step.fresh.length, fresh: step.fresh.length });
  }
  if (step.fresh.length === 0) return false;
  log.info("sentinel.fresh", {
    block,
    count: step.fresh.length,
    ids: step.fresh.map((event) => event.id),
    rules: step.fresh.map((event) => event.rule_id),
  });
  onFresh(step.fresh);
  return true;
}

/**
 * 盯住一个哨兵块：每来一轮新数据就推进「见过哪些 / 哪些在高亮」的状态，有新事件时回调，
 * 并在最早一个高亮到期时把它撤掉。返回停止函数。
 * 放在 React 之外（订阅 blockStore），这样提示音与通知不依赖渲染时机。
 *
 * 块正在对账（status 为 loading：刚进页面，或从别的页面切回来）时先不看：这时 store 里留着的
 * 是离开前的旧数据，拿它当基线，对账回来的事件——人不在这一页时产生的——就会全被当成新的。
 * 切回来时页面组件往往先挂载、订阅范围随后才切换，所以对账开始前可能已经拿旧数据建过基线：
 * 一看到对账开始就把它作废，等对账后的第一份数据重建。对账失败（网络还没通）时手上仍是旧数据，同样继续等。
 */
export function watchSentinels(options: WatchDeps): () => void {
  const deps = { block: "sentinels" as const, ...options };
  const { block: name, blockStore, nowMs, track } = deps;
  let last: readonly SentinelEvent[] | null = null;
  let timer: ReturnType<typeof setTimeout> | null = null;
  const arm = (): void => {
    if (timer !== null) clearTimeout(timer);
    const next = nextExpiry(track.getState());
    timer = next === null ? null : setTimeout(expire, Math.max(0, next - nowMs()));
  };
  const expire = (): void => {
    track.setState((state) => expireFresh(state, nowMs()));
    arm();
  };
  const hold = (held: number): void => {
    if (last === null && track.getState().seen === null) {
      log.debug("sentinel.baseline_deferred", { block: name, held });
      return;
    }
    log.info("sentinel.baseline_reset", { block: name, held, seen: track.getState().seen?.size ?? 0 });
    last = null;
    if (timer !== null) clearTimeout(timer);
    timer = null;
    track.setState(() => EMPTY_TRACK);
  };
  const onBlocks = (): void => {
    const block = blockStore.getState()[name];
    const events = block.envelope?.payload.events ?? null;
    if (events === null) return;
    const failed = track.getState().seen === null && block.error !== null;
    if (block.status === "loading" || failed) {
      hold(events.length);
      return;
    }
    if (events === last) return;
    last = events;
    if (advance(deps, events)) arm();
  };
  onBlocks();
  const unsubscribe = blockStore.subscribe(onBlocks);
  return () => {
    unsubscribe();
    if (timer !== null) clearTimeout(timer);
  };
}

/** 盯一个块，返回其中正在高亮的事件 id → 到期时刻。 */
function useBlockWatch(block: SentinelBlockName, onFresh: WatchDeps["onFresh"]): TrackState["freshUntil"] {
  const { blockStore, nowMs } = useServices();
  const [track] = useState(() => createStore<TrackState>(EMPTY_TRACK));
  const onFreshRef = useRef(onFresh);
  useEffect(() => {
    onFreshRef.current = onFresh;
  }, [onFresh]);
  useEffect(() => {
    // 数据源换了（进出历史回放）：另一边见过的事件不能当基线，从头建。
    track.setState(() => EMPTY_TRACK);
    return watchSentinels({
      block,
      blockStore,
      nowMs,
      track,
      onFresh: (fresh) => {
        onFreshRef.current(fresh);
      },
    });
  }, [block, blockStore, nowMs, track]);
  return useSyncExternalStore(track.subscribe, track.getState).freshUntil;
}

/**
 * 返回两个哨兵块里当前应当高亮的事件 id。onFresh 在某个块的一轮数据里出现新事件时被调用一次
 * （用来响提示音 / 弹通知）。每个块在组件挂载后收到的第一轮数据只当基线，不算新事件。
 */
export function useSentinelWatch(onFresh: WatchDeps["onFresh"]): ReadonlySet<string> {
  const market = useBlockWatch("sentinels", onFresh);
  const chain = useBlockWatch("chain_sentinels", onFresh);
  return useMemo(() => new Set([...market.keys(), ...chain.keys()]), [market, chain]);
}

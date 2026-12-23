import { useEffect, useLayoutEffect, useMemo, useRef } from "react";
import { useSearchParams } from "react-router";

import { NO_BLOCKS, usePageScope } from "../../app/pageScope.ts";
import type { PrefsApi } from "../../app/prefsContext.ts";
import type { AppServices } from "../../app/servicesContext.ts";
import { APP_CONFIG } from "../../config.ts";
import type { FetchSnapshotFn } from "../../data/history.ts";
import { createReplaySource } from "../../data/replaySource.ts";
import type { ReplaySource } from "../../data/replaySource.ts";
import type { StreamStatus } from "../../data/stream.ts";
import { createLogger } from "../../lib/logger.ts";
import { createStore } from "../../lib/store.ts";
import type { ReplayApi } from "./replayContext.ts";
import { parseAt, withAt } from "./replayUrl.ts";

const log = createLogger("replay.mode");

const ENTER_GRID_MS = 60_000;

/** 回放期间没有实时通道：是主动停的，不是断线。 */
const NO_LIVE = createStore<StreamStatus>("paused");

const ALERTS_LOCKED = "回放时不提醒，回到实时后按你的设置恢复";

/** 回放时刻以地址为准：能收藏、能转发，浏览器后退就能退出。只在数据页面上生效。 */
export function useReplayControl(nowMs: () => number): ReplayApi {
  const [params, setParams] = useSearchParams();
  const onDataPage = usePageScope() !== null;
  const atMs = onDataPage ? parseAt(params) : null;

  // 还没到的时刻没有意义（多半是手改地址），退回此刻。
  useEffect(() => {
    const now = nowMs();
    if (atMs === null || atMs <= now) return;
    log.warn("replay.future_clamped", { atMs, now });
    setParams((prev) => withAt(prev, now), { replace: true });
  }, [atMs, nowMs, setParams]);

  return useMemo<ReplayApi>(
    () => ({
      atMs,
      enter: () => {
        const now = nowMs();
        const target = now - (now % ENTER_GRID_MS);
        log.info("replay.enter", { atMs: target });
        setParams((prev) => withAt(prev, target));
      },
      moveTo: (nextMs) => {
        setParams((prev) => withAt(prev, nextMs), { replace: true });
      },
      exit: () => {
        log.info("replay.exit", { atMs });
        setParams((prev) => withAt(prev, null));
      },
    }),
    [atMs, nowMs, setParams],
  );
}

/** 一次回放用一个数据源；移动时刻时沿用，退出即丢弃。 */
export function useReplaySource(
  atMs: number | null,
  nowMs: () => number,
  fetchSnapshotFn: FetchSnapshotFn | undefined,
): ReplaySource | null {
  const replaying = atMs !== null;
  const source = useMemo(
    () =>
      replaying
        ? createReplaySource({
            symbol: APP_CONFIG.terminal.symbol,
            nowMs,
            ...(fetchSnapshotFn ? { fetchSnapshotFn } : {}),
          })
        : null,
    [fetchSnapshotFn, nowMs, replaying],
  );
  // 在绘制之前就把旧时刻的内容标成加载中，免得它按新时刻闪一下「数据过期」。
  useLayoutEffect(() => {
    if (atMs !== null) source?.blockStore.moveTo(atMs);
  }, [atMs, source]);
  return source;
}

/** 回放期间交给页面的服务：块、价格、时钟与同步都换成那个时刻的，会话与订阅范围照旧。 */
export function useReplayServices(
  base: AppServices,
  source: ReplaySource | null,
  atMs: number | null,
): AppServices {
  return useMemo(() => {
    if (source === null || atMs === null) return base;
    return {
      ...base,
      blockStore: source.blockStore,
      priceStore: source.priceStore,
      priceFeed: source.priceFeed,
      liveStore: NO_LIVE,
      nowMs: () => atMs,
      startSync: () => source.start(atMs, base.syncScope),
    };
  }, [atMs, base, source]);
}

/** 回放期间提示音与浏览器通知一律按关闭处理、开关停用，也不改用户存下的偏好。 */
export function useQuietPrefs(base: PrefsApi, replaying: boolean): PrefsApi {
  return useMemo(
    () =>
      replaying
        ? {
            ...base,
            prefs: { ...base.prefs, sentinelSound: false, sentinelNotify: false },
            setSentinelAlert: () => undefined,
            alertsLocked: ALERTS_LOCKED,
          }
        : base,
    [base, replaying],
  );
}

/**
 * 退出回放时，实时数据停在进入回放之前。先标成对账中（同步随后接手，与它共用同一次请求）：
 * 不误报「数据过期」，离开期间产生的哨兵事件也不会被当成刚发生的去响铃。
 */
export function useResumeLive(base: AppServices, replaying: boolean): void {
  const blocks = usePageScope()?.blocks ?? NO_BLOCKS;
  const wasReplaying = useRef(replaying);
  useLayoutEffect(() => {
    const left = wasReplaying.current && !replaying;
    wasReplaying.current = replaying;
    if (!left) return;
    log.info("replay.live_resumed", { blocks });
    for (const name of blocks) void base.blockStore.refresh(name, { resume: true });
  }, [base, blocks, replaying]);
}

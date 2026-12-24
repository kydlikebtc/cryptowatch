import { createContext, use } from "react";

import { APP_CONFIG } from "../config.ts";
import type { BlockName } from "../contract/index.ts";
import { fetchMe, login, logout } from "../data/auth.ts";
import type { LoginResult, Me } from "../data/auth.ts";
import { createBlockStore } from "../data/blockStore.ts";
import type { BlockStore } from "../data/blockStore.ts";
import { onServerTime } from "../data/http.ts";
import { createPriceFeed, createPriceStore } from "../data/price.ts";
import type { PriceFeed, PriceStore } from "../data/price.ts";
import { createBlockStream } from "../data/stream.ts";
import type { StreamStatus } from "../data/stream.ts";
import { startSync } from "../data/sync.ts";
import type { PrefsStorage } from "../lib/prefs.ts";
import { createServerClock } from "../lib/serverClock.ts";
import { createStore } from "../lib/store.ts";
import type { Store } from "../lib/store.ts";

/** 组件依赖的全部外部能力；测试里整体替换成假的。 */
export interface AppServices {
  readonly blockStore: BlockStore;
  /** SSE 通道状态。 */
  readonly liveStore: Store<StreamStatus>;
  /** 实时价（SSE 的 price 事件 + /api/price 兜底）。 */
  readonly priceStore: PriceStore;
  readonly priceFeed: PriceFeed;
  readonly auth: {
    login: (code: string) => Promise<LoginResult>;
    logout: () => Promise<void>;
    fetchMe: () => Promise<Me>;
  };
  /** 现在要同步的块：由路由、提醒开关与页面是否在后台决定（见 app/pageScope.ts），同步过程中可以随时切换。 */
  readonly syncScope: Store<readonly BlockName[]>;
  /** 启动数据同步（SSE + 兜底轮询），只同步 syncScope 里的块；返回停止函数。 */
  startSync: () => () => void;
  /** 按服务端时钟校正后的当前时间（数据年龄用它算）。 */
  readonly nowMs: () => number;
  readonly storage: PrefsStorage;
}

function createPriceServices(
  nowMs: () => number,
  liveStore: Store<StreamStatus>,
): Pick<AppServices, "priceStore" | "priceFeed"> {
  const { symbol, price } = APP_CONFIG.terminal;
  const priceStore = createPriceStore({ symbol, nowMs });
  const priceFeed = createPriceFeed({
    store: priceStore,
    symbol,
    pollMs: price.pollMs,
    staleMs: price.staleMs,
    nowMs,
    isStreamOpen: () => liveStore.getState() === "open",
  });
  return { priceStore, priceFeed };
}

export function createDefaultServices(): AppServices {
  const blockStore = createBlockStore();
  const syncScope = createStore<readonly BlockName[]>([]);
  const liveStore = createStore<StreamStatus>("closed");
  const setLive = (status: StreamStatus): void => {
    liveStore.setState(() => status);
  };
  // 页面存活期间一直订阅：任何接口响应的 Date 头与 SSE 心跳都是校时样本。
  const clock = createServerClock({
    localNowMs: () => Date.now(),
    toleranceMs: APP_CONFIG.clock.toleranceMs,
  });
  onServerTime(clock.observe);
  const { priceStore, priceFeed } = createPriceServices(clock.nowMs, liveStore);
  return {
    blockStore,
    syncScope,
    liveStore,
    priceStore,
    priceFeed,
    auth: { login: (code) => login(code), logout: () => logout(), fetchMe: () => fetchMe() },
    startSync: () => {
      const stop = startSync({
        store: blockStore,
        scope: syncScope,
        fallbackPollMs: APP_CONFIG.sync.fallbackPollMs,
        streamDownPollMs: APP_CONFIG.sync.streamDownPollMs,
        onStatus: setLive,
        createStream: (handlers) =>
          createBlockStream({
            url: APP_CONFIG.api.stream,
            backoff: APP_CONFIG.sync.backoff,
            onBlock: handlers.onBlock,
            onStatus: handlers.onStatus,
            onPing: clock.observe,
            onPrice: priceStore.apply,
          }),
      });
      return () => {
        stop();
        setLive("closed");
      };
    },
    nowMs: clock.nowMs,
    storage: window.localStorage,
  };
}

export const ServicesContext = createContext<AppServices | null>(null);

export function useServices(): AppServices {
  const services = use(ServicesContext);
  if (!services) throw new Error("useServices 必须在 ServicesContext 内使用");
  return services;
}

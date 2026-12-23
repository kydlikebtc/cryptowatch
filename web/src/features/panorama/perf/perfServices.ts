import type { AppServices } from "../../../app/servicesContext.ts";
import type { BlockName, PriceTick } from "../../../contract/index.ts";
import { createBlockStore } from "../../../data/blockStore.ts";
import type { FetchBlockFn } from "../../../data/blockStore.ts";
import { createPriceStore } from "../../../data/price.ts";
import type { StreamStatus } from "../../../data/stream.ts";
import type { PrefsStorage } from "../../../lib/prefs.ts";
import { createStore } from "../../../lib/store.ts";
import { PERF_BLOCKS, isPerfBlock } from "./worstCase.ts";
import type { PerfEnvelopes } from "./worstCase.ts";

export interface PerfServices extends AppServices {
  /** 备好下一份数据（内容相同、对象全新）；复制的开销留在计时之外。 */
  readonly prepare: () => void;
  /** 重新「拉取」全部块，取到的是最近一次备好的那份。 */
  readonly reload: () => Promise<void>;
  readonly pushPrice: (price: number) => void;
}

const unavailable = (): Promise<never> => Promise.reject(new Error("性能测量页不提供登录"));

/** 真实的块存储与价格存储，只把取数换成内存里的最坏样例；时间以样例的生成时刻为起点往前走。 */
export function createPerfServices(
  envelopes: PerfEnvelopes,
  storage: PrefsStorage,
  clock: () => number = () => performance.now(),
): PerfServices {
  const started = clock();
  const nowMs = (): number => envelopes.panorama.generated_ms + 1_000 + (clock() - started);
  let current = envelopes;
  const fetchBlockFn = (name: BlockName) => {
    if (!isPerfBlock(name)) return Promise.resolve({ status: "no_data" as const });
    const envelope = current[name];
    return Promise.resolve({ status: "ok" as const, envelope, etag: `"${envelope.content_hash}"` });
  };
  const blockStore = createBlockStore({ fetchBlockFn: fetchBlockFn as unknown as FetchBlockFn, nowMs });
  const symbol = envelopes.panorama.payload.symbol;
  const priceStore = createPriceStore({ symbol, nowMs });
  return {
    blockStore,
    priceStore,
    priceFeed: { retain: () => () => undefined },
    syncScope: createStore<readonly BlockName[]>(PERF_BLOCKS),
    liveStore: createStore<StreamStatus>("open"),
    auth: { login: unavailable, logout: unavailable, fetchMe: unavailable },
    startSync: () => () => undefined,
    nowMs,
    storage,
    prepare: () => {
      current = structuredClone(envelopes);
    },
    reload: async () => {
      await Promise.all(PERF_BLOCKS.map((name) => blockStore.refresh(name)));
    },
    pushPrice: (price) => {
      const tick: PriceTick = { symbol, price, ts_ms: Math.floor(nowMs()) };
      priceStore.apply(tick);
    },
  };
}

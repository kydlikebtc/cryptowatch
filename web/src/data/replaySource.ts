import type { BlockName } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";
import { createStore } from "../lib/store.ts";
import type { Store } from "../lib/store.ts";
import type { BlockStore } from "./blockStore.ts";
import type { FetchSnapshotFn } from "./history.ts";
import type { PriceFeed, PriceState, PriceStore } from "./price.ts";
import { createReplayStore } from "./replayStore.ts";
import type { ReplayStore } from "./replayStore.ts";
import type { SyncScope } from "./sync.ts";

const log = createLogger("data.replaySource");

/** 暂时性失败后多久重试一次（服务端给了等待时间时以服务端为准）。 */
const DEFAULT_RETRY_MS = 5_000;

const NOT_STARTED = 0;

const NO_PRICE: PriceState = { tick: null, receivedAtMs: null };

/**
 * 回放时的「实时价」：取该时刻 market 块里的价格。receivedAtMs 恒为 null，
 * 页面因此按「快照价」展示，既不标「实时」也不误报「价格延迟」。
 */
export function createReplayPriceStore(blockStore: BlockStore, symbol: string): PriceStore {
  let cachedFor: object | null = null;
  let cached = NO_PRICE;
  const read = (): PriceState => {
    const envelope = blockStore.getState().market.envelope;
    if (envelope === cachedFor) return cached;
    cachedFor = envelope;
    const price = envelope?.payload.symbol === symbol ? envelope.payload.price : null;
    cached =
      envelope === null || price === null
        ? NO_PRICE
        : { tick: { symbol: envelope.payload.symbol, price, ts_ms: envelope.generated_ms }, receivedAtMs: null };
    return cached;
  };
  return {
    getState: read,
    subscribe: blockStore.subscribe,
    apply: () => false,
    reset: () => undefined,
  };
}

interface RunOptions {
  readonly store: ReplayStore;
  readonly scope: SyncScope;
  readonly retryMs: number;
}

/** 停在某个时刻期间的一轮读取：范围内的块各取一次，只有暂时性失败才重试；没有轮询，也没有推送。 */
class ReplayRun {
  private readonly options: RunOptions;
  private readonly timers = new Map<BlockName, ReturnType<typeof setTimeout>>();
  private blocks: readonly BlockName[] = [];
  private unsubscribe: (() => void) | null = null;
  private stopped = false;

  constructor(options: RunOptions) {
    this.options = options;
  }

  start(): void {
    const { scope } = this.options;
    this.enter(scope.getState());
    this.unsubscribe = scope.subscribe(() => {
      this.enter(scope.getState());
    });
  }

  halt(): void {
    this.stopped = true;
    this.unsubscribe?.();
    for (const timer of this.timers.values()) clearTimeout(timer);
    this.timers.clear();
  }

  retryLater(name: BlockName, delayMs: number | null): void {
    if (this.stopped || !this.blocks.includes(name)) return;
    const waitMs = delayMs ?? this.options.retryMs;
    log.info("replay.retry_scheduled", { name, waitMs });
    clearTimeout(this.timers.get(name));
    this.timers.set(
      name,
      setTimeout(() => {
        this.timers.delete(name);
        void this.options.store.refresh(name);
      }, waitMs),
    );
  }

  private enter(next: readonly BlockName[]): void {
    const previous = this.blocks;
    this.blocks = next;
    for (const name of previous.filter((block) => !next.includes(block))) {
      clearTimeout(this.timers.get(name));
      this.timers.delete(name);
    }
    for (const name of next) {
      if (!previous.includes(name)) void this.options.store.refresh(name);
    }
  }
}

export interface ReplaySource {
  readonly blockStore: ReplayStore;
  readonly priceStore: PriceStore;
  readonly priceFeed: PriceFeed;
  /** 开始读取过没有。会话确认之后才会开始，要登录的旁路请求（可回看的范围）等它变真再发。 */
  readonly started: Pick<Store<boolean>, "getState" | "subscribe">;
  /** 换到 atMs 并读取 scope 里的块；返回停止函数。再次调用会自动停掉上一轮。 */
  readonly start: (atMs: number, scope: SyncScope) => () => void;
}

export interface ReplaySourceOptions {
  readonly symbol: string;
  readonly retryMs?: number;
  readonly fetchSnapshotFn?: FetchSnapshotFn;
  /** 真实的当前时间，见 ReplayStoreDeps。 */
  readonly nowMs?: () => number;
}

/** 回放数据源：替换实时的块存储、实时价与同步，一次进入回放用一个。 */
export function createReplaySource(options: ReplaySourceOptions): ReplaySource {
  const { symbol, retryMs = DEFAULT_RETRY_MS, fetchSnapshotFn, nowMs } = options;
  let current: ReplayRun | null = null;
  const started = createStore(false);
  const blockStore = createReplayStore({
    atMs: NOT_STARTED, // start 会先换到要看的时刻，再发第一个请求
    ...(fetchSnapshotFn ? { fetchSnapshotFn } : {}),
    ...(nowMs ? { nowMs } : {}),
    onRetryable: (name, delayMs) => {
      current?.retryLater(name, delayMs);
    },
  });
  return {
    blockStore,
    priceStore: createReplayPriceStore(blockStore, symbol),
    priceFeed: { retain: () => () => undefined },
    started,
    start: (atMs, scope) => {
      current?.halt();
      const run = new ReplayRun({ store: blockStore, scope, retryMs });
      current = run;
      log.info("replay.started", { atMs, blocks: scope.getState() });
      blockStore.moveTo(atMs);
      run.start();
      started.setState(() => true);
      return () => {
        run.halt();
      };
    },
  };
}

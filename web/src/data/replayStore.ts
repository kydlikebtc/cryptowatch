import { BLOCK_NAMES, ContractError } from "../contract/index.ts";
import type { BlockName } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";
import { createStore } from "../lib/store.ts";
import type { BlockState, BlockStore, BlocksState, RefreshOutcome } from "./blockStore.ts";
import { fetchSnapshot } from "./history.ts";
import type { FetchSnapshotFn, FetchSnapshotResult, SnapshotTimes } from "./history.ts";
import { UnauthorizedError } from "./http.ts";
import { describeReplayFailure } from "./replayErrors.ts";
import { createSnapshotCache } from "./snapshotCache.ts";
import type { SnapshotCache } from "./snapshotCache.ts";

const log = createLogger("data.replayStore");

export type SnapshotsByBlock = { readonly [N in BlockName]?: SnapshotTimes };

/** 与实时的 BlockStore 同一套接口（卡片不用改），取的是某个历史时刻的快照。 */
export interface ReplayStore extends BlockStore {
  /** 换到另一个时刻：已有内容标成加载中，由调用方接着 refresh 需要的块。 */
  readonly moveTo: (atMs: number) => void;
  /** 各块当前快照在归档里的原始时刻；没有快照的块不在里面。 */
  readonly getSnapshots: () => SnapshotsByBlock;
}

export interface ReplayStoreDeps {
  readonly atMs: number;
  readonly fetchSnapshotFn?: FetchSnapshotFn;
  /** 某个块因暂时性问题没取到；delayMs 是服务端要求的等待时间，没说为 null。 */
  readonly onRetryable?: (name: BlockName, delayMs: number | null) => void;
  /** 真实的当前时间（不是回放时刻）：太近的时刻不缓存。 */
  readonly nowMs?: () => number;
}

interface ReplayState {
  readonly blocks: BlocksState;
  readonly snapshots: SnapshotsByBlock;
}

type AnyBlockState = BlockState<BlockName>;
type LoadResult = FetchSnapshotResult<BlockName> | { readonly status: "failed"; readonly error: unknown };

const IDLE = {
  status: "idle",
  envelope: null,
  error: null,
  fetchedAtMs: null,
  refreshing: false,
  confirmedMs: undefined,
} as const;
const INITIAL: ReplayState = {
  blocks: Object.fromEntries(BLOCK_NAMES.map((name) => [name, IDLE])) as BlocksState,
  snapshots: {},
};

/**
 * 数据年龄按「最后确认时刻」算，并截到回放时刻：归档里内容不变时只推进它，当时已经停更的块照样显示
 * 延迟 / 过期，正常的不会误报。信封的 generated_ms 不动：归档抽稀后它可能比确认时刻早几分钟，
 * 卡片标题与价格写的必须是内容真正的时刻。
 */
function confirmedAt(snapshot: SnapshotTimes, atMs: number): number {
  return Math.min(Math.max(snapshot.lastSeenMs, snapshot.generatedMs), atMs);
}

function withBlock(
  state: ReplayState,
  name: BlockName,
  patch: Partial<AnyBlockState>,
  snapshot?: SnapshotTimes | null,
): ReplayState {
  const blocks = { ...state.blocks, [name]: { ...state.blocks[name], ...patch } };
  if (snapshot === undefined) return { ...state, blocks };
  const others = Object.fromEntries(Object.entries(state.snapshots).filter(([key]) => key !== name));
  return { blocks, snapshots: snapshot === null ? others : { ...others, [name]: snapshot } };
}

function asLoading(state: ReplayState): ReplayState {
  const blocks = Object.fromEntries(
    BLOCK_NAMES.map((name) => {
      const block = state.blocks[name];
      return [name, block.status === "idle" ? block : { ...block, status: "loading", error: null }];
    }),
  ) as BlocksState;
  return { ...state, blocks };
}

class ReplayLoader {
  readonly store = createStore<ReplayState>(INITIAL);
  private atMs: number;
  /** 每次 reset 加一：清空之后才回来的结果不再写入。 */
  private epoch = 0;
  private readonly inFlight = new Map<BlockName, Promise<RefreshOutcome>>();
  private readonly fetchFn: FetchSnapshotFn;
  private readonly onRetryable: NonNullable<ReplayStoreDeps["onRetryable"]>;
  private readonly cache: SnapshotCache;

  constructor(deps: ReplayStoreDeps) {
    this.atMs = deps.atMs;
    this.fetchFn = deps.fetchSnapshotFn ?? ((name, atMs) => fetchSnapshot(name, atMs));
    this.onRetryable = deps.onRetryable ?? (() => undefined);
    this.cache = createSnapshotCache({ nowMs: deps.nowMs ?? (() => Date.now()) });
  }

  moveTo(atMs: number): void {
    if (atMs === this.atMs) return;
    log.info("replay.moved", { fromMs: this.atMs, toMs: atMs });
    this.atMs = atMs;
    this.store.setState(asLoading);
  }

  reset(): void {
    this.epoch += 1;
    this.cache.clear();
    this.store.setState(() => INITIAL);
  }

  /** 每个块最多一个在途请求；拖动滑块时中间经过的时刻不会各发一次。 */
  refresh(name: BlockName): Promise<RefreshOutcome> {
    const pending = this.inFlight.get(name);
    if (pending) return pending;
    this.store.setState((state) => withBlock(state, name, { refreshing: true, status: "loading" }));
    const started = this.load(name);
    this.inFlight.set(name, started);
    return started;
  }

  private async load(name: BlockName): Promise<RefreshOutcome> {
    const { epoch } = this;
    let requestedMs: number;
    let result: LoadResult;
    do {
      requestedMs = this.atMs;
      result = await this.attempt(name, requestedMs);
    } while (requestedMs !== this.atMs && epoch === this.epoch);
    // 先摘掉在途标记再写状态：写状态会同步通知订阅者，它们可能立刻要求重新读取。
    this.inFlight.delete(name);
    if (epoch !== this.epoch) return "unchanged";
    return this.settle(name, requestedMs, result);
  }

  private async attempt(name: BlockName, atMs: number): Promise<LoadResult> {
    const known = this.cache.get(name, atMs);
    if (known !== null) return known;
    const { epoch } = this;
    try {
      const result = await this.fetchFn(name, atMs);
      if (epoch === this.epoch) this.cache.put(name, atMs, result);
      return result;
    } catch (error) {
      return { status: "failed", error };
    }
  }

  private settle(name: BlockName, atMs: number, result: LoadResult): RefreshOutcome {
    if (result.status === "failed") return this.fail(name, atMs, result.error);
    const settled = { error: null, fetchedAtMs: atMs, refreshing: false };
    if (result.status === "no_snapshot") {
      this.store.setState((state) =>
        withBlock(state, name, { ...settled, status: "no_data", envelope: null, confirmedMs: undefined }, null),
      );
      return "no_data";
    }
    const { envelope, snapshot } = result;
    const confirmedMs = confirmedAt(snapshot, atMs);
    // 分两步：先以「加载中」换上新内容，再转为就绪。哨兵流在加载中会作废旧基线，
    // 于是换时刻带出来的历史事件不会被当成新事件高亮。
    this.store.setState((state) =>
      withBlock(state, name, { status: "loading", envelope, confirmedMs }, snapshot),
    );
    this.store.setState((state) => withBlock(state, name, { ...settled, status: "ready" }));
    return "updated";
  }

  private fail(name: BlockName, atMs: number, error: unknown): RefreshOutcome {
    if (error instanceof UnauthorizedError) {
      this.store.setState((state) => withBlock(state, name, IDLE, null));
      return "unauthorized";
    }
    const { text, retryable, retryAfterMs } = describeReplayFailure(error);
    const issues = error instanceof ContractError ? error.issues : undefined;
    log.warn("replay.snapshot_failed", { name, atMs, error, issues, retryable, retryAfterMs });
    // 旧内容属于别的时刻，不能留着冒充这个时刻。
    const patch = { ...IDLE, status: "error", error: text } as const;
    this.store.setState((state) => withBlock(state, name, patch, null));
    if (retryable) this.onRetryable(name, retryAfterMs);
    return "error";
  }
}

export function createReplayStore(deps: ReplayStoreDeps): ReplayStore {
  const loader = new ReplayLoader(deps);
  return {
    getState: () => loader.store.getState().blocks,
    subscribe: loader.store.subscribe,
    refresh: (name) => loader.refresh(name),
    reset: () => {
      loader.reset();
    },
    moveTo: (atMs) => {
      loader.moveTo(atMs);
    },
    getSnapshots: () => loader.store.getState().snapshots,
  };
}

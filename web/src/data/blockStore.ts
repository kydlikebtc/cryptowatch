import { BLOCK_NAMES, ContractError, SchemaVersionError } from "../contract/index.ts";
import type { BlockName, EnvelopeByBlock } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";
import { createStore } from "../lib/store.ts";
import { fetchBlock } from "./blocks.ts";
import type { FetchBlockResult } from "./blocks.ts";
import { ApiError, UnauthorizedError } from "./http.ts";

const log = createLogger("data.blockStore");

export type BlockStatus = "idle" | "loading" | "ready" | "no_data" | "error";

export interface BlockState<N extends BlockName> {
  readonly status: BlockStatus;
  readonly envelope: EnvelopeByBlock[N] | null;
  /** 最近一次刷新失败的说明（中文，可直接展示）；成功后清空。 */
  readonly error: string | null;
  /** 最近一次与服务器对账成功（200 或 304）的本地时间。 */
  readonly fetchedAtMs: number | null;
  readonly refreshing: boolean;
  /**
   * 这份内容最后一次被确认仍然如此的时刻，只有历史回放会给：归档里内容不变（或被抽稀）时信封不会重发，
   * 「生成于何时」与「当时还在不在更新」是两件事。没给就以信封的生成时刻为准（见 confirmedMsOf）。
   */
  readonly confirmedMs?: number | undefined;
}

/** 判断延迟 / 过期用的时刻；内容是哪一刻的，仍看信封的 generated_ms。没有数据为 null。 */
export function confirmedMsOf<N extends BlockName>(state: BlockState<N>): number | null {
  return state.envelope === null ? null : (state.confirmedMs ?? state.envelope.generated_ms);
}

export type BlocksState = { readonly [N in BlockName]: BlockState<N> };

export type RefreshOutcome = "updated" | "unchanged" | "no_data" | "error" | "unauthorized";

export type FetchBlockFn = <N extends BlockName>(
  name: N,
  options: { readonly etag: string | null },
) => Promise<FetchBlockResult<N>>;

export interface BlockStore {
  readonly getState: () => BlocksState;
  readonly subscribe: (listener: () => void) => () => void;
  /**
   * 拉取一个块；同一个块的并发调用共用一次请求。永不抛错。
   * requeue：调用方知道服务端刚换了数据（收到推送）。此时在途的请求可能是在换数据之前发出的，
   * 不能直接合并进去，要等它结束后再拉一次。
   * resume：见 RefreshOptions。
   */
  readonly refresh: (name: BlockName, options?: RefreshOptions) => Promise<RefreshOutcome>;
  readonly reset: () => void;
}

export interface RefreshOptions {
  readonly requeue?: boolean;
  /**
   * 这个块刚重新进入订阅范围（之前没在同步）。旧数据继续展示，但状态回到 loading，
   * 对账完成前不拿它的年龄去判断「延迟 / 过期」——变旧是因为页面没在拉，不是服务端停更。
   */
  readonly resume?: boolean;
}

export interface BlockStoreDeps {
  readonly fetchBlockFn?: FetchBlockFn;
  readonly nowMs?: () => number;
}

type AnyBlockState = BlockState<BlockName>;

interface Transition {
  readonly outcome: RefreshOutcome;
  readonly patch: Partial<AnyBlockState>;
  /** string = 记住新 ETag；null = 清掉；undefined = 不动。 */
  readonly etag?: string | null;
}

const IDLE = { status: "idle", envelope: null, error: null, fetchedAtMs: null, refreshing: false } as const;
const INITIAL = Object.fromEntries(BLOCK_NAMES.map((name) => [name, IDLE])) as BlocksState;

function describeError(error: unknown): string {
  if (error instanceof SchemaVersionError) {
    return `数据版本不兼容（服务端 ${error.received}，当前页面版本较旧或较新），请刷新页面；仍然如此请联系管理员。`;
  }
  if (error instanceof ContractError) return "服务器返回的数据格式与当前页面版本不一致，请刷新页面。";
  if (error instanceof ApiError && error.status === 0) return "网络连接失败，稍后会自动重试。";
  if (error instanceof ApiError) return `服务器返回错误（${error.status} ${error.code}），稍后会自动重试。`;
  return "读取数据时出现未知错误，稍后会自动重试。";
}

/** 304 时内容没变，但服务端可能重新算过：把更新的生成时刻并进现有信封。 */
function withGeneratedMs(previous: AnyBlockState, generatedMs: number | null | undefined): Partial<AnyBlockState> {
  const envelope = previous.envelope;
  if (envelope === null || typeof generatedMs !== "number" || generatedMs <= envelope.generated_ms) return {};
  return { envelope: { ...envelope, generated_ms: generatedMs } };
}

function onResult(result: FetchBlockResult<BlockName>, previous: AnyBlockState, nowMs: number): Transition {
  const settled = { error: null, fetchedAtMs: nowMs, refreshing: false };
  if (result.status === "ok") {
    return {
      outcome: "updated",
      patch: { ...settled, status: "ready", envelope: result.envelope },
      etag: result.etag,
    };
  }
  if (result.status === "not_modified") {
    return {
      outcome: "unchanged",
      patch: { ...settled, status: "ready", ...withGeneratedMs(previous, result.generatedMs) },
    };
  }
  return { outcome: "no_data", patch: { ...settled, status: "no_data", envelope: null }, etag: null };
}

function onFailure(name: BlockName, previous: AnyBlockState, error: unknown): Transition {
  const hadData = previous.envelope !== null;
  if (error instanceof UnauthorizedError) {
    return { outcome: "unauthorized", patch: { refreshing: false, status: hadData ? "ready" : "idle" } };
  }
  const issues = error instanceof ContractError ? error.issues : undefined;
  log.error("refresh.failed", { name, error, issues, hadData });
  return {
    outcome: "error",
    patch: { refreshing: false, status: hadData ? "ready" : "error", error: describeError(error) },
  };
}

type Refresh = BlockStore["refresh"];

/**
 * 把并发刷新合并成一次请求；requeue 的调用在在途请求结束后再补拉一次（每个块最多排一次）。
 * resume 的调用也合并进在途的请求，但要用 onResume 先标成对账中：断网时那次请求可能很久才有结果。
 */
function coalesce(
  run: (name: BlockName, resume: boolean) => Promise<RefreshOutcome>,
  onResume: (name: BlockName) => void,
): Refresh {
  const inFlight = new Map<BlockName, Promise<RefreshOutcome>>();
  const requeued = new Map<BlockName, Promise<RefreshOutcome>>();

  const refresh: Refresh = (name, options = {}) => {
    const pending = inFlight.get(name);
    if (!pending) {
      const started = run(name, options.resume === true).finally(() => {
        inFlight.delete(name);
      });
      inFlight.set(name, started);
      return started;
    }
    if (options.resume === true) onResume(name);
    if (options.requeue !== true) return pending;
    const queued = requeued.get(name);
    if (queued) return queued;
    log.debug("refresh.requeued", { name });
    const followUp = pending.then(() => {
      requeued.delete(name);
      return refresh(name);
    });
    requeued.set(name, followUp);
    return followUp;
  };
  return refresh;
}

export function createBlockStore(deps: BlockStoreDeps = {}): BlockStore {
  const fetchFn: FetchBlockFn = deps.fetchBlockFn ?? ((name, options) => fetchBlock(name, options));
  const nowMs = deps.nowMs ?? (() => Date.now());
  const store = createStore<BlocksState>(INITIAL);
  const etags = new Map<BlockName, string>();

  const commit = (name: BlockName, transition: Transition): RefreshOutcome => {
    if (typeof transition.etag === "string") etags.set(name, transition.etag);
    if (transition.etag === null) etags.delete(name);
    store.setState((state) => ({ ...state, [name]: { ...state[name], ...transition.patch } }));
    return transition.outcome;
  };

  const run = async (name: BlockName, resume: boolean): Promise<RefreshOutcome> => {
    const before = store.getState()[name];
    const status = before.envelope && !resume ? before.status : "loading";
    commit(name, { outcome: "unchanged", patch: { refreshing: true, status } });
    try {
      const result = await fetchFn(name, { etag: etags.get(name) ?? null });
      return commit(name, onResult(result, store.getState()[name], nowMs()));
    } catch (error) {
      return commit(name, onFailure(name, store.getState()[name], error));
    }
  };

  const refresh = coalesce(run, (name) => {
    commit(name, { outcome: "unchanged", patch: { status: "loading" } });
  });

  return {
    getState: store.getState,
    subscribe: store.subscribe,
    refresh,
    reset: () => {
      for (const name of BLOCK_NAMES) etags.delete(name);
      store.setState(() => INITIAL);
    },
  };
}

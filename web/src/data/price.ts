import { APP_CONFIG } from "../config.ts";
import { PriceTickSchema } from "../contract/index.ts";
import type { PriceTick } from "../contract/index.ts";
import { createLogger } from "../lib/logger.ts";
import { createStore } from "../lib/store.ts";
import { ApiError, UnauthorizedError, apiFetch, errorFromResponse, readErrorCode } from "./http.ts";
import type { FetchFn } from "./http.ts";

const log = createLogger("data.price");

const HTTP_OK = 200;
const HTTP_UNAVAILABLE = 503;

export type FetchPriceResult =
  | { readonly status: "ok"; readonly tick: PriceTick }
  | { readonly status: "no_data" };

async function readTick(response: Response): Promise<PriceTick> {
  let body: unknown;
  try {
    body = (await response.json()) as unknown;
  } catch (error) {
    log.error("price.bad_json", { error });
    throw new ApiError(response.status, "bad_price", "实时价响应不是合法的 JSON");
  }
  const parsed = PriceTickSchema.safeParse(body);
  if (!parsed.success) {
    log.error("price.bad_shape", { issues: parsed.error.issues.slice(0, 3).map((i) => i.message) });
    throw new ApiError(response.status, "bad_price", "实时价响应不符合契约");
  }
  return parsed.data;
}

/**
 * 实时价的兜底接口（SSE 收不到 price 事件时用）。
 * 503 no_data 表示中继还没收到过价格；401 抛 UnauthorizedError；其余失败抛 ApiError。
 */
export async function fetchPrice(
  symbol: string,
  options: { readonly fetchFn?: FetchFn } = {},
): Promise<FetchPriceResult> {
  const response = await apiFetch(
    `${APP_CONFIG.api.price}?symbol=${encodeURIComponent(symbol)}`,
    { cache: "no-store" },
    options.fetchFn ? { fetchFn: options.fetchFn } : {},
  );
  if (response.status === HTTP_UNAVAILABLE) {
    const code = await readErrorCode(response);
    if (code === "no_data") return { status: "no_data" };
    throw new ApiError(HTTP_UNAVAILABLE, code ?? "http_503");
  }
  if (response.status !== HTTP_OK) throw await errorFromResponse(response);
  return { status: "ok", tick: await readTick(response) };
}

export interface PriceState {
  readonly tick: PriceTick | null;
  /** 这条价格到达页面的时刻（按服务端时钟校正后的本地时间）。 */
  readonly receivedAtMs: number | null;
}

export interface PriceStore {
  readonly getState: () => PriceState;
  readonly subscribe: (listener: () => void) => () => void;
  /** 写入一条价格；被丢弃（别的标的 / 乱序 / 重复）时返回 false。 */
  readonly apply: (tick: PriceTick) => boolean;
  readonly reset: () => void;
}

const EMPTY: PriceState = { tick: null, receivedAtMs: null };

export function createPriceStore(deps: {
  readonly symbol: string;
  readonly nowMs: () => number;
}): PriceStore {
  const store = createStore<PriceState>(EMPTY);
  const apply = (tick: PriceTick): boolean => {
    const current = store.getState().tick;
    if (tick.symbol !== deps.symbol) return false;
    if (current !== null) {
      // SSE 与兜底轮询两路并行，可能乱序或重复；重复的价不算「更新」。
      if (tick.ts_ms < current.ts_ms) return false;
      if (tick.ts_ms === current.ts_ms && tick.price === current.price) return false;
    }
    store.setState(() => ({ tick, receivedAtMs: deps.nowMs() }));
    return true;
  };
  return {
    getState: store.getState,
    subscribe: store.subscribe,
    apply,
    reset: () => {
      store.setState(() => EMPTY);
    },
  };
}

export type PriceFreshness = "none" | "live" | "delayed";

export interface PriceLimits {
  /** 超过这么久没有新价算「价格延迟」。 */
  readonly staleMs: number;
  /** 用行情时刻判断时留出的校时误差。 */
  readonly clockToleranceMs: number;
}

/**
 * 价格是否还新鲜。两条都要满足才算 live：
 * 距上次收到新价不超过 staleMs；行情时刻本身也没有旧到离谱（兜底接口可能返回陈旧缓存）。
 */
export function priceFreshness(state: PriceState, nowMs: number, limits: PriceLimits): PriceFreshness {
  if (state.tick === null || state.receivedAtMs === null) return "none";
  if (nowMs - state.receivedAtMs > limits.staleMs) return "delayed";
  if (nowMs - state.tick.ts_ms > limits.staleMs + limits.clockToleranceMs) return "delayed";
  return "live";
}

export interface StallWindow {
  readonly nowMs: number;
  /** 从哪一刻开始盯的。更早收到的价不拿来算：变旧是因为页面之前没在收，不是行情停了。 */
  readonly sinceMs: number;
  /** 超过这么久没更新才算断。 */
  readonly limitMs: number;
}

/**
 * 实时价从哪一刻起就没再更新；没超过时限为 null。
 * 与 priceFreshness 一样两条都看（收到的时刻、行情时刻），但时限宽松得多：用来判断到价提醒还靠不靠得住。
 */
export function priceStalledSince(state: PriceState, { nowMs, sinceMs, limitMs }: StallWindow): number | null {
  const { tick, receivedAtMs } = state;
  const heard = tick !== null && receivedAtMs !== null && receivedAtMs >= sinceMs;
  const lastMs = heard ? Math.min(receivedAtMs, tick.ts_ms) : sinceMs;
  return nowMs - lastMs > limitMs ? lastMs : null;
}

export interface PriceFeedOptions {
  readonly store: PriceStore;
  readonly symbol: string;
  readonly fetchPriceFn?: (symbol: string) => Promise<FetchPriceResult>;
  readonly pollMs: number;
  readonly staleMs: number;
  readonly nowMs: () => number;
  /** 实时通道此刻是否连通（连通且价格新鲜时不轮询）。 */
  readonly isStreamOpen: () => boolean;
}

export interface PriceFeed {
  /** 登记一个需要实时价的使用者，返回注销函数。没有使用者时不发任何请求。 */
  readonly retain: () => () => void;
}

/** 兜底轮询：只在有页面需要价格、且 SSE 没在正常送价时才请求 /api/price。 */
class FallbackPoller {
  private readonly options: PriceFeedOptions;
  private readonly fetchPriceFn: (symbol: string) => Promise<FetchPriceResult>;
  private users = 0;
  private timer: ReturnType<typeof setInterval> | null = null;
  private inFlight = false;
  private halted = false;

  constructor(options: PriceFeedOptions) {
    this.options = options;
    this.fetchPriceFn = options.fetchPriceFn ?? ((symbol) => fetchPrice(symbol));
  }

  retain(): () => void {
    this.users += 1;
    if (this.users === 1) this.start();
    let released = false;
    return () => {
      if (released) return;
      released = true;
      this.users -= 1;
      if (this.users === 0) this.stop();
    };
  }

  private start(): void {
    this.halted = false;
    log.info("price.fallback_started", { pollMs: this.options.pollMs });
    void this.poll();
    this.timer = setInterval(() => {
      void this.poll();
    }, this.options.pollMs);
  }

  private stop(): void {
    if (this.timer !== null) clearInterval(this.timer);
    this.timer = null;
    log.info("price.fallback_stopped", {});
  }

  private needed(): boolean {
    const { store, staleMs, nowMs, isStreamOpen } = this.options;
    const { receivedAtMs } = store.getState();
    return !isStreamOpen() || receivedAtMs === null || nowMs() - receivedAtMs > staleMs;
  }

  private async poll(): Promise<void> {
    if (this.halted || this.inFlight || this.users === 0 || !this.needed()) return;
    this.inFlight = true;
    try {
      const result = await this.fetchPriceFn(this.options.symbol);
      if (result.status === "ok") this.options.store.apply(result.tick);
      log.debug("price.fallback_polled", { status: result.status });
    } catch (error) {
      if (error instanceof UnauthorizedError) {
        // 会话失效由全局 401 处理负责跳转；这里只需别再打接口。
        this.halted = true;
        this.stop();
        return;
      }
      log.warn("price.fallback_failed", { error });
    } finally {
      this.inFlight = false;
    }
  }
}

export function createPriceFeed(options: PriceFeedOptions): PriceFeed {
  const poller = new FallbackPoller(options);
  return { retain: () => poller.retain() };
}

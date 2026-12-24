import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { PriceTick } from "../contract/index.ts";
import { rawPriceTick } from "../test/fixtures.ts";
import { jsonResponse, queuedFetch } from "../test/http.ts";
import { ApiError, UnauthorizedError } from "./http.ts";
import { createPriceFeed, createPriceStore, fetchPrice, priceFreshness, priceStalledSince } from "./price.ts";
import type { FetchPriceResult } from "./price.ts";

const TICK: PriceTick = { symbol: "BTC", price: 97_412.5, ts_ms: 1_000_000 };

describe("fetchPrice", () => {
  it("200：校验后返回实时价，请求带上 symbol", async () => {
    const fetchFn = queuedFetch(jsonResponse(rawPriceTick()));
    const result = await fetchPrice("BTC", { fetchFn });
    expect(result).toEqual({ status: "ok", tick: rawPriceTick() });
    expect(fetchFn.mock.calls[0]![0]).toBe("/api/price?symbol=BTC");
    expect(fetchFn.mock.calls[0]![1]?.cache).toBe("no-store");
  });

  it("503 no_data：中继还没收到过价格", async () => {
    const fetchFn = queuedFetch(jsonResponse({ error: "no_data" }, { status: 503 }));
    expect(await fetchPrice("BTC", { fetchFn })).toEqual({ status: "no_data" });
  });

  it("其它状态码抛 ApiError；401 抛 UnauthorizedError", async () => {
    await expect(
      fetchPrice("BTC", { fetchFn: queuedFetch(jsonResponse({ error: "internal" }, { status: 500 })) }),
    ).rejects.toMatchObject({ status: 500, code: "internal" });
    await expect(
      fetchPrice("BTC", { fetchFn: queuedFetch(jsonResponse({ error: "overloaded" }, { status: 503 })) }),
    ).rejects.toBeInstanceOf(ApiError);
    await expect(
      fetchPrice("BTC", { fetchFn: queuedFetch(jsonResponse({}, { status: 401 })) }),
    ).rejects.toBeInstanceOf(UnauthorizedError);
  });

  it("响应形状不对或不是 JSON：抛 ApiError(bad_price)", async () => {
    await expect(
      fetchPrice("BTC", { fetchFn: queuedFetch(jsonResponse({ symbol: "BTC", price: "x" })) }),
    ).rejects.toMatchObject({ code: "bad_price" });
    await expect(
      fetchPrice("BTC", { fetchFn: queuedFetch(new Response("<html>", { status: 200 })) }),
    ).rejects.toMatchObject({ code: "bad_price" });
  });
});

describe("createPriceStore", () => {
  it("记录最新价与收到时刻；通知订阅者", () => {
    let now = 5_000;
    const store = createPriceStore({ symbol: "BTC", nowMs: () => now });
    const listener = vi.fn();
    store.subscribe(listener);
    expect(store.getState()).toEqual({ tick: null, receivedAtMs: null });
    expect(store.apply(TICK)).toBe(true);
    expect(store.getState()).toEqual({ tick: TICK, receivedAtMs: 5_000 });
    now = 6_000;
    expect(store.apply({ ...TICK, price: 97_500, ts_ms: TICK.ts_ms + 1000 })).toBe(true);
    expect(store.getState().receivedAtMs).toBe(6_000);
    expect(listener).toHaveBeenCalledTimes(2);
  });

  it("丢弃别的标的、乱序的旧价与完全重复的价（不刷新收到时刻）", () => {
    let now = 5_000;
    const store = createPriceStore({ symbol: "BTC", nowMs: () => now });
    store.apply(TICK);
    now = 9_000;
    expect(store.apply({ ...TICK, symbol: "ETH", ts_ms: TICK.ts_ms + 5 })).toBe(false);
    expect(store.apply({ ...TICK, price: 1, ts_ms: TICK.ts_ms - 1 })).toBe(false);
    expect(store.apply({ ...TICK })).toBe(false);
    expect(store.getState()).toEqual({ tick: TICK, receivedAtMs: 5_000 });
  });

  it("reset 清空", () => {
    const store = createPriceStore({ symbol: "BTC", nowMs: () => 1 });
    store.apply(TICK);
    store.reset();
    expect(store.getState().tick).toBeNull();
  });
});

describe("priceFreshness", () => {
  const limits = { staleMs: 10_000, clockToleranceMs: 5_000 };

  it("没有价格是 none；刚收到是 live", () => {
    expect(priceFreshness({ tick: null, receivedAtMs: null }, 0, limits)).toBe("none");
    expect(priceFreshness({ tick: TICK, receivedAtMs: 1_000_000 }, 1_009_999, limits)).toBe("live");
  });

  it("超过 10 秒没有新价是 delayed", () => {
    expect(priceFreshness({ tick: TICK, receivedAtMs: 1_000_000 }, 1_010_001, limits)).toBe("delayed");
  });

  it("刚收到但行情时刻本身很旧（兜底接口返回的陈旧缓存）也是 delayed", () => {
    const state = { tick: TICK, receivedAtMs: 1_020_000 };
    expect(priceFreshness(state, 1_020_000, limits)).toBe("delayed");
    // 行情时刻的判断留出校时误差：只旧 12 秒时不误报。
    expect(priceFreshness({ tick: TICK, receivedAtMs: 1_012_000 }, 1_012_000, limits)).toBe("live");
  });
});

describe("priceStalledSince", () => {
  const LIMIT = 300_000;
  const at = (nowMs: number, sinceMs = 0) => ({ nowMs, sinceMs, limitMs: LIMIT });
  const state = (receivedAtMs: number, tsMs = receivedAtMs) => ({ tick: { ...TICK, ts_ms: tsMs }, receivedAtMs });

  it("超过时限才算断，返回最后一次更新的时刻", () => {
    expect(priceStalledSince(state(1_000_000), at(1_000_000 + LIMIT))).toBeNull();
    expect(priceStalledSince(state(1_000_000), at(1_000_001 + LIMIT))).toBe(1_000_000);
  });

  it("刚收到但行情时刻本身早就旧了（兜底接口返回的陈旧缓存）：也算断", () => {
    expect(priceStalledSince(state(2_000_000, 1_000_000), at(2_000_000))).toBe(1_000_000);
  });

  it("从没收到过、或手上的价是 sinceMs 之前的：从 sinceMs 算起", () => {
    const none = { tick: null, receivedAtMs: null };
    for (const held of [none, state(1_000_000)]) {
      expect(priceStalledSince(held, at(5_000_000 + LIMIT, 5_000_000))).toBeNull();
      expect(priceStalledSince(held, at(5_000_001 + LIMIT, 5_000_000))).toBe(5_000_000);
    }
  });
});

describe("createPriceFeed", () => {
  beforeEach(() => {
    vi.useFakeTimers();
  });
  afterEach(() => {
    vi.useRealTimers();
  });

  function setup(replies: (FetchPriceResult | Error)[], streamOpen = true) {
    let now = 0;
    vi.setSystemTime(0);
    const nowMs = () => now + Date.now();
    const store = createPriceStore({ symbol: "BTC", nowMs });
    const fetchPriceFn = vi.fn<(symbol: string) => Promise<FetchPriceResult>>(() => {
      const reply = replies.shift() ?? { status: "no_data" as const };
      return reply instanceof Error ? Promise.reject(reply) : Promise.resolve(reply);
    });
    const state = { streamOpen };
    const feed = createPriceFeed({
      store,
      symbol: "BTC",
      fetchPriceFn,
      pollMs: 5_000,
      staleMs: 10_000,
      nowMs,
      isStreamOpen: () => state.streamOpen,
    });
    return {
      store,
      feed,
      fetchPriceFn,
      state,
      shift: (ms: number) => {
        now += ms;
      },
    };
  }

  it("有人订阅时立刻拉一次兜底价；实时通道正常且价格新鲜时不再轮询", async () => {
    const { store, feed, fetchPriceFn } = setup([{ status: "ok", tick: TICK }]);
    const release = feed.retain();
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchPriceFn).toHaveBeenCalledExactlyOnceWith("BTC");
    expect(store.getState().tick).toEqual(TICK);
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchPriceFn).toHaveBeenCalledTimes(1);
    release();
  });

  it("价格超过阈值没更新、或实时通道断开时按间隔轮询", async () => {
    const { feed, fetchPriceFn, state } = setup([{ status: "ok", tick: TICK }]);
    const release = feed.retain();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(15_000);
    // 10 秒后价格变旧：第 15 秒那次轮询会去拉。
    expect(fetchPriceFn).toHaveBeenCalledTimes(2);
    state.streamOpen = false;
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchPriceFn).toHaveBeenCalledTimes(3);
    release();
  });

  it("没人订阅就不请求；最后一个订阅者离开后停止轮询", async () => {
    const { feed, fetchPriceFn } = setup([], false);
    await vi.advanceTimersByTimeAsync(20_000);
    expect(fetchPriceFn).not.toHaveBeenCalled();
    const a = feed.retain();
    const b = feed.retain();
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchPriceFn).toHaveBeenCalledTimes(1);
    a();
    a();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(fetchPriceFn).toHaveBeenCalledTimes(2);
    b();
    await vi.advanceTimersByTimeAsync(20_000);
    expect(fetchPriceFn).toHaveBeenCalledTimes(2);
  });

  it("兜底请求失败不抛错，下一轮继续；上一次还没回来时不叠加请求", async () => {
    const { feed, fetchPriceFn, store } = setup(
      [new ApiError(500, "internal"), { status: "ok", tick: TICK }],
      false,
    );
    const release = feed.retain();
    await vi.advanceTimersByTimeAsync(0);
    expect(store.getState().tick).toBeNull();
    await vi.advanceTimersByTimeAsync(5_000);
    expect(store.getState().tick).toEqual(TICK);
    expect(fetchPriceFn).toHaveBeenCalledTimes(2);
    release();
  });

  it("会话失效（401）后停止轮询", async () => {
    const { feed, fetchPriceFn } = setup([new UnauthorizedError()], false);
    feed.retain();
    await vi.advanceTimersByTimeAsync(30_000);
    expect(fetchPriceFn).toHaveBeenCalledTimes(1);
  });
});

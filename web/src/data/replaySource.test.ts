import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { BlockName, EnvelopeByBlock, MarketEnvelope } from "../contract/index.ts";
import { createStore } from "../lib/store.ts";
import { blockFixture } from "../test/fixtures.ts";
import { RateLimitedError } from "./history.ts";
import type { FetchSnapshotFn, FetchSnapshotResult } from "./history.ts";
import { ApiError } from "./http.ts";
import { priceFreshness } from "./price.ts";
import { createReplaySource } from "./replaySource.ts";

const T0 = 1_797_674_400_000;
const RETRY_MS = 5_000;

type Loose = (name: BlockName, atMs: number) => Promise<FetchSnapshotResult<BlockName>>;

const ok: Loose = (name, atMs) => {
  const envelope: EnvelopeByBlock[BlockName] = { ...blockFixture(name), generated_ms: atMs - 1000 };
  return Promise.resolve({
    status: "ok",
    envelope,
    snapshot: { generatedMs: atMs - 1000, lastSeenMs: atMs - 1000 },
  });
};

function setup(impl: Loose = ok, blocks: readonly BlockName[] = ["market", "range"]) {
  const fetchFn = vi.fn(impl);
  const source = createReplaySource({
    symbol: "BTC",
    retryMs: RETRY_MS,
    fetchSnapshotFn: fetchFn as unknown as FetchSnapshotFn,
  });
  const scope = createStore<readonly BlockName[]>(blocks);
  const calls = () => fetchFn.mock.calls.map(([name, at]) => `${name}@${at - T0}`);
  return { source, scope, fetchFn, calls };
}

const flush = () => vi.advanceTimersByTimeAsync(0);

beforeEach(() => {
  vi.useFakeTimers();
});
afterEach(() => {
  vi.useRealTimers();
});

describe("createReplaySource", () => {
  it("停在一个时刻：订阅范围内的块各取一次，之后不轮询", async () => {
    const { source, scope, calls } = setup();
    const stop = source.start(T0, scope);
    await vi.advanceTimersByTimeAsync(600_000);
    expect(calls()).toEqual(["market@0", "range@0"]);
    expect(source.blockStore.getState().market.status).toBe("ready");
    stop();
  });

  it("开始过一次之后才算会话就绪；换时刻不会来回翻", async () => {
    const { source, scope } = setup();
    const seen: boolean[] = [];
    source.started.subscribe(() => {
      seen.push(source.started.getState());
    });
    expect(source.started.getState()).toBe(false);
    source.start(T0, scope)();
    source.start(T0 + 300_000, scope);
    await flush();
    expect(source.started.getState()).toBe(true);
    expect(seen).toEqual([true]);
  });

  it("换时刻：停掉旧的、按新时刻重新取", async () => {
    const { source, scope, calls } = setup();
    source.start(T0, scope)();
    source.start(T0 + 300_000, scope);
    await flush();
    // 第一次的请求还在途时就换了时刻：同一个块只会再补一次最新时刻的。
    expect(calls()).toEqual(["market@0", "range@0", "market@300000", "range@300000"]);
    expect(source.blockStore.getState().market.envelope!.generated_ms).toBe(T0 + 299_000);
  });

  it("切换页面时只取新进入范围的块；停止后不再响应", async () => {
    const { source, scope, calls } = setup(ok, ["market"]);
    const stop = source.start(T0, scope);
    await flush();
    scope.setState(() => ["market", "core"]);
    await flush();
    expect(calls()).toEqual(["market@0", "core@0"]);
    stop();
    scope.setState(() => ["squeeze"]);
    await flush();
    expect(calls()).toHaveLength(2);
  });

  it("暂时性失败会自动重试：限速按服务端给的时间等", async () => {
    let failures: Error[] = [new RateLimitedError(9_000), new ApiError(0, "network")];
    const { source, scope, calls } = setup(
      (name, at) => {
        const [error, ...rest] = failures;
        failures = rest;
        return error ? Promise.reject(error) : ok(name, at);
      },
      ["market"],
    );
    source.start(T0, scope);
    await vi.advanceTimersByTimeAsync(8_999);
    expect(calls()).toHaveLength(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(calls()).toHaveLength(2);
    expect(source.blockStore.getState().market.error).toContain("网络连接失败");
    await vi.advanceTimersByTimeAsync(RETRY_MS);
    expect(calls()).toHaveLength(3);
    expect(source.blockStore.getState().market.status).toBe("ready");
  });

  it("停止或离开范围后，排好的重试不再发请求", async () => {
    const { source, scope, calls } = setup(() => Promise.reject(new ApiError(0, "network")), [
      "market",
      "range",
    ]);
    const stop = source.start(T0, scope);
    await flush();
    scope.setState(() => ["range"]);
    await vi.advanceTimersByTimeAsync(RETRY_MS);
    expect(calls()).toEqual(["market@0", "range@0", "range@0"]);
    stop();
    await vi.advanceTimersByTimeAsync(RETRY_MS * 10);
    expect(calls()).toHaveLength(3);
  });

  it("旧的停止函数晚到，不会停掉新时刻的重试", async () => {
    const { source, scope, calls } = setup(() => Promise.reject(new ApiError(0, "network")), ["market"]);
    const stopOld = source.start(T0, scope);
    await flush();
    source.start(T0 + 1, scope);
    stopOld();
    await flush();
    await vi.advanceTimersByTimeAsync(RETRY_MS);
    expect(calls()).toEqual(["market@0", "market@1", "market@1"]);
  });
});

describe("回放时的实时价", () => {
  const limits = { staleMs: 10_000, clockToleranceMs: 5_000 };

  it("用该时刻 market 块里的价格，标成快照价而不是「实时」或「延迟」", async () => {
    const { source, scope } = setup(ok, ["market"]);
    expect(source.priceStore.getState().tick).toBeNull();
    const listener = vi.fn();
    source.priceStore.subscribe(listener);
    source.start(T0, scope);
    await flush();
    const state = source.priceStore.getState();
    const market = source.blockStore.getState().market.envelope!;
    expect(state.tick).toEqual({ symbol: "BTC", price: market.payload.price, ts_ms: market.generated_ms });
    expect(priceFreshness(state, T0, limits)).toBe("none");
    expect(source.priceStore.getState()).toBe(state); // 引用稳定，useSyncExternalStore 才不会死循环
    expect(listener).toHaveBeenCalled();
  });

  it("不接受推送来的价格，也不启动兜底轮询", async () => {
    const { source, scope } = setup(ok, ["market"]);
    source.start(T0, scope);
    await flush();
    const before = source.priceStore.getState();
    expect(source.priceStore.apply({ symbol: "BTC", price: 1, ts_ms: T0 })).toBe(false);
    source.priceStore.reset();
    source.priceFeed.retain()();
    expect(source.priceStore.getState()).toBe(before);
  });

  it.each([
    ["价格缺失", { price: null }],
    ["别的标的", { symbol: "ETH" }],
  ])("%s时没有价格", async (_label, patch) => {
    const { source, scope } = setup(
      async (name, at) => {
        const result = await ok(name, at);
        if (result.status !== "ok") return result;
        const envelope = result.envelope as MarketEnvelope;
        return { ...result, envelope: { ...envelope, payload: { ...envelope.payload, ...patch } } };
      },
      ["market"],
    );
    source.start(T0, scope);
    await flush();
    expect(source.priceStore.getState()).toEqual({ tick: null, receivedAtMs: null });
  });
});

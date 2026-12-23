import { describe, expect, it, vi } from "vitest";

import { ContractError, SchemaVersionError } from "../contract/index.ts";
import type { BlockName, EnvelopeByBlock } from "../contract/index.ts";
import { blockFixture } from "../test/fixtures.ts";
import { RateLimitedError } from "./history.ts";
import type { FetchSnapshotFn, FetchSnapshotResult } from "./history.ts";
import { ApiError, UnauthorizedError } from "./http.ts";
import { createReplayStore } from "./replayStore.ts";

const T0 = 1_797_674_400_000;
const MIN = 60_000;

function snap<N extends BlockName>(
  name: N,
  generatedMs: number,
  lastSeenMs: number = generatedMs,
): FetchSnapshotResult<N> {
  const envelope = { ...blockFixture(name), generated_ms: generatedMs } as EnvelopeByBlock[N];
  return { status: "ok", envelope, snapshot: { generatedMs, lastSeenMs } };
}

type Loose = (name: BlockName, atMs: number) => Promise<FetchSnapshotResult<BlockName>>;

function setup(fetchImpl: Loose, atMs = T0 + 10 * MIN, nowMs = T0 + 1440 * MIN) {
  const fetchFn = vi.fn(fetchImpl);
  const onRetryable = vi.fn();
  const store = createReplayStore({
    atMs,
    fetchSnapshotFn: fetchFn as unknown as FetchSnapshotFn,
    onRetryable,
    nowMs: () => nowMs,
  });
  return { store, fetchFn, onRetryable };
}

/** 手动放行的请求。 */
function deferred() {
  const pending: { at: number; resolve: (result: FetchSnapshotResult<BlockName>) => void }[] = [];
  const impl: Loose = (_name, at) =>
    new Promise((resolve) => {
      pending.push({ at, resolve });
    });
  return { pending, impl };
}

describe("createReplayStore", () => {
  it("取当前回放时刻的快照；标题用生成时刻，数据年龄按 min(last_seen, at) 算", async () => {
    const { store, fetchFn } = setup(() => Promise.resolve(snap("market", T0, T0 + 4 * MIN)));
    expect(await store.refresh("market")).toBe("updated");
    expect(fetchFn).toHaveBeenCalledWith("market", T0 + 10 * MIN);
    const state = store.getState().market;
    expect(state).toMatchObject({ status: "ready", error: null, refreshing: false });
    // 归档抽稀之后，最后确认会比内容晚几分钟：内容是哪一刻的必须照实写，不能拿确认时刻顶替。
    expect(state.envelope!.generated_ms).toBe(T0);
    // 最后一次确认在 +4 分钟：回放到 +10 分钟时它已经停更 6 分钟，卡片据此标过期。
    expect(state.confirmedMs).toBe(T0 + 4 * MIN);
    expect(store.getSnapshots().market).toEqual({ generatedMs: T0, lastSeenMs: T0 + 4 * MIN });
  });

  it("确认时刻晚于 at 的，不会显示成「来自未来」", async () => {
    const { store } = setup(() => Promise.resolve(snap("market", T0, T0 + 60 * MIN)));
    await store.refresh("market");
    expect(store.getState().market).toMatchObject({ confirmedMs: T0 + 10 * MIN });
    expect(store.getState().market.envelope!.generated_ms).toBe(T0);
  });

  it("该时刻没有快照：按没有数据处理，不留上一个时刻的内容", async () => {
    const replies = [snap("market", T0), { status: "no_snapshot" } as const];
    const { store } = setup(() => Promise.resolve(replies.shift()!));
    await store.refresh("market");
    store.moveTo(T0 - MIN);
    expect(await store.refresh("market")).toBe("no_data");
    expect(store.getState().market).toMatchObject({ status: "no_data", envelope: null, error: null });
    expect(store.getState().market.confirmedMs).toBeUndefined();
    expect(store.getSnapshots().market).toBeUndefined();
  });

  it("主版本不同的块只报自己的错，不影响别的块，也不留旧内容", async () => {
    const { store, onRetryable } = setup((name, at) =>
      name === "market" && at < T0
        ? Promise.reject(new SchemaVersionError("market", "market-9.0", [1]))
        : Promise.resolve(snap(name, T0)),
    );
    await store.refresh("market");
    store.moveTo(T0 - MIN);
    expect(await store.refresh("market")).toBe("error");
    expect(await store.refresh("range")).toBe("updated");
    const { market, range } = store.getState();
    expect(market).toMatchObject({ status: "error", envelope: null });
    expect(market.error).toContain("该时刻的快照版本不兼容");
    expect(range.status).toBe("ready");
    expect(onRetryable).not.toHaveBeenCalled(); // 重试也不会变好
  });

  it.each([
    [new ContractError("market", ["payload: 缺字段"]), "快照内容与当前页面不一致", null],
    [new ApiError(403, "out_of_range"), "超出可回看的范围", null],
    [new ApiError(404, "not_found"), "没有启用历史回放", null],
    [new ApiError(503, "archive_unavailable"), "归档暂时不可用", [null]],
    [new ApiError(0, "network"), "网络连接失败", [null]],
    [new RateLimitedError(7000), "读取太频繁", [7000]],
    [new ApiError(400, "bad_at"), "400 bad_at", null],
    [new Error("boom"), "未知错误", null],
  ])("失败 %s 有对应的说明，只有暂时性的才重试", async (error, text, retry) => {
    const { store, onRetryable } = setup(() => Promise.reject(error));
    expect(await store.refresh("market")).toBe("error");
    expect(store.getState().market.error).toContain(text);
    if (retry === null) expect(onRetryable).not.toHaveBeenCalled();
    else expect(onRetryable).toHaveBeenCalledWith("market", ...retry);
  });

  it("会话失效时回到未加载状态，由全局 401 处理负责跳转", async () => {
    const { store } = setup(() => Promise.reject(new UnauthorizedError()));
    expect(await store.refresh("market")).toBe("unauthorized");
    expect(store.getState().market).toMatchObject({ status: "idle", refreshing: false });
  });

  it("请求途中换了时刻：旧时刻的结果直接丢掉，只提交最新时刻的", async () => {
    const { pending, impl } = deferred();
    const { store, fetchFn } = setup(impl);
    const seen: number[] = [];
    store.subscribe(() => {
      const envelope = store.getState().market.envelope;
      if (envelope) seen.push(envelope.generated_ms);
    });
    const first = store.refresh("market");
    store.moveTo(T0 + 20 * MIN);
    const second = store.refresh("market"); // 与在途的共用一次
    store.moveTo(T0 + 30 * MIN);
    pending[0]!.resolve(snap("market", T0 + 9 * MIN));
    await vi.waitFor(() => {
      expect(pending).toHaveLength(2);
    });
    expect(pending[1]!.at).toBe(T0 + 30 * MIN); // 中间那个时刻不必再取
    pending[1]!.resolve(snap("market", T0 + 29 * MIN));
    expect(await first).toBe("updated");
    expect(await second).toBe("updated");
    expect(new Set(seen)).toEqual(new Set([T0 + 29 * MIN]));
    expect(fetchFn).toHaveBeenCalledTimes(2);
    store.moveTo(T0 + 60 * MIN);
    void store.refresh("market");
    expect(fetchFn).toHaveBeenCalledTimes(3); // 结束之后可以再取
  });

  it("新内容先以「对账中」出现再转为就绪：哨兵流据此重建基线，不会把历史事件当成新事件", async () => {
    const { store } = setup(() => Promise.resolve(snap("sentinels", T0)));
    const seen: string[] = [];
    store.subscribe(() => {
      const block = store.getState().sentinels;
      if (block.envelope) seen.push(block.status);
    });
    await store.refresh("sentinels");
    expect(seen).toEqual(["loading", "ready"]);
  });

  it("换时刻后、新内容到达前，旧内容标成加载中（不拿它的年龄判断延迟）", async () => {
    const { store } = setup(() => Promise.resolve(snap("market", T0)));
    await store.refresh("market");
    store.moveTo(T0 + 40 * MIN);
    expect(store.getState().market).toMatchObject({ status: "loading", error: null });
    expect(store.getState().market.envelope).not.toBeNull();
    expect(store.getState().range.status).toBe("idle");
    const before = store.getState();
    store.moveTo(T0 + 40 * MIN); // 时刻没变就什么都不动
    expect(store.getState()).toBe(before);
  });

  it("回到看过的时刻、或同一份快照还沿用的时刻：不再发请求", async () => {
    const { store, fetchFn } = setup((name, at) => Promise.resolve(snap(name, at - 7 * MIN, at - 2 * MIN)));
    await store.refresh("market"); // +10 分钟，内容生成于 +3 分钟
    store.moveTo(T0 + 20 * MIN);
    await store.refresh("market");
    expect(fetchFn).toHaveBeenCalledTimes(2);
    for (const minute of [10, 5, 20]) {
      store.moveTo(T0 + minute * MIN);
      expect(await store.refresh("market")).toBe("updated");
    }
    expect(fetchFn).toHaveBeenCalledTimes(2);
    expect(store.getState().market.envelope!.generated_ms).toBe(T0 + 13 * MIN);
    store.moveTo(T0 + 5 * MIN);
    await store.refresh("market");
    // 年龄仍按正在看的时刻算，不沿用缓存那次的。
    expect(store.getState().market).toMatchObject({ confirmedMs: T0 + 5 * MIN, status: "ready" });
    store.moveTo(T0 + 30 * MIN);
    await store.refresh("market");
    expect(fetchFn).toHaveBeenCalledTimes(3);
  });

  it("失败不缓存：重试会真的再取一次", async () => {
    const replies = [() => Promise.reject(new ApiError(0, "network")), () => Promise.resolve(snap("market", T0))];
    const { store, fetchFn } = setup(() => replies.shift()!());
    expect(await store.refresh("market")).toBe("error");
    expect(await store.refresh("market")).toBe("updated");
    expect(fetchFn).toHaveBeenCalledTimes(2);
  });

  it("reset 清空内容与缓存", async () => {
    const { store, fetchFn } = setup(() => Promise.resolve(snap("market", T0)));
    await store.refresh("market");
    store.reset();
    await store.refresh("market");
    expect(fetchFn).toHaveBeenCalledTimes(2);
    store.reset();
    expect(store.getState().market).toMatchObject({ status: "idle", envelope: null });
    expect(store.getSnapshots()).toEqual({});
  });
});

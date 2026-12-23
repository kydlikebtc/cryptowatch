import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import type { BlockName } from "../contract/index.ts";
import { createStore } from "../lib/store.ts";
import { blockFixture, coreFixture, squeezeFixture } from "../test/fixtures.ts";
import type { FetchBlockFn } from "./blockStore.ts";
import { createBlockStore } from "./blockStore.ts";
import { UnauthorizedError } from "./http.ts";
import type { BlockEvent, StreamStatus } from "./stream.ts";
import { startSync } from "./sync.ts";

const squeeze = squeezeFixture();
const core = coreFixture();
const market = blockFixture("market");
const CADENCE_MS = squeeze.cadence_s * 1000;
const FALLBACK_MS = 30_000;
const STREAM_DOWN_MS = 60_000;

type Mode = "ok" | "no_data" | "unauthorized";

function setup(mode: { current: Mode } = { current: "ok" }) {
  const fetchBlockFn = vi.fn((name: string, opts: { etag: string | null }) => {
    if (mode.current === "unauthorized") return Promise.reject(new UnauthorizedError());
    if (mode.current === "no_data") return Promise.resolve({ status: "no_data" });
    if (opts.etag) return Promise.resolve({ status: "not_modified" });
    const envelope = name === "squeeze" ? squeeze : name === "market" ? market : core;
    return Promise.resolve({ status: "ok", envelope, etag: `"${envelope.content_hash}"` });
  });
  const store = createBlockStore({ fetchBlockFn: fetchBlockFn as unknown as FetchBlockFn, nowMs: () => 0 });
  const handlers: { onBlock?: (e: BlockEvent) => void; onStatus?: (s: StreamStatus) => void } = {};
  const stream = { start: vi.fn(), stop: vi.fn() };
  const statuses: StreamStatus[] = [];
  const scope = createStore<readonly BlockName[]>(["squeeze", "core"]);
  const stop = startSync({
    store,
    scope,
    fallbackPollMs: FALLBACK_MS,
    streamDownPollMs: STREAM_DOWN_MS,
    createStream: (h) => {
      handlers.onBlock = h.onBlock;
      handlers.onStatus = h.onStatus;
      return stream;
    },
    onStatus: (s) => statuses.push(s),
  });
  const callsFor = (name: string) => fetchBlockFn.mock.calls.filter((c) => c[0] === name).length;
  return { store, scope, stream, handlers, stop, callsFor, statuses, fetchBlockFn };
}

beforeEach(() => {
  vi.useFakeTimers();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("startSync", () => {
  it("启动时立即拉取每个块并打开 SSE", async () => {
    const { store, stream, callsFor } = setup();
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(1);
    expect(callsFor("core")).toBe(1);
    expect(stream.start).toHaveBeenCalledTimes(1);
    expect(store.getState().squeeze.status).toBe("ready");
  });

  it("以 cadence_s 为周期兜底轮询", async () => {
    const { callsFor } = setup();
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(CADENCE_MS - 1);
    expect(callsFor("squeeze")).toBe(1);
    await vi.advanceTimersByTimeAsync(1);
    expect(callsFor("squeeze")).toBe(2);
    await vi.advanceTimersByTimeAsync(CADENCE_MS);
    expect(callsFor("squeeze")).toBe(3);
  });

  it("还没有数据时按较短的兜底间隔重试", async () => {
    const { callsFor } = setup({ current: "no_data" });
    await vi.advanceTimersByTimeAsync(0);
    await vi.advanceTimersByTimeAsync(FALLBACK_MS);
    expect(callsFor("squeeze")).toBe(2);
  });

  it("SSE 的 block 事件：哈希变了才重新拉取", async () => {
    const { handlers, callsFor } = setup();
    await vi.advanceTimersByTimeAsync(0);
    handlers.onBlock!({ name: "squeeze", content_hash: squeeze.content_hash, generated_ms: 1 });
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(1);
    handlers.onBlock!({ name: "squeeze", content_hash: "f".repeat(64), generated_ms: 2 });
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(2);
    expect(callsFor("core")).toBe(1);
  });

  it("忽略不认识的块名", async () => {
    const { handlers, fetchBlockFn } = setup();
    await vi.advanceTimersByTimeAsync(0);
    const before = fetchBlockFn.mock.calls.length;
    handlers.onBlock!({ name: "derivatives", content_hash: "x", generated_ms: 2 });
    await vi.advanceTimersByTimeAsync(0);
    expect(fetchBlockFn.mock.calls.length).toBe(before);
  });

  it("SSE 断线时补拉一次，重连成功后再补拉一次", async () => {
    const { handlers, callsFor, statuses } = setup();
    await vi.advanceTimersByTimeAsync(0);
    handlers.onStatus!("open");
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(1);

    handlers.onStatus!("reconnecting");
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(2);
    handlers.onStatus!("reconnecting");
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(2);

    handlers.onStatus!("open");
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(3);
    expect(statuses).toEqual(["open", "reconnecting", "reconnecting", "open"]);
  });

  it("遇到 401 后停止 SSE 与轮询", async () => {
    const mode = { current: "ok" as Mode };
    const { stream, callsFor } = setup(mode);
    await vi.advanceTimersByTimeAsync(0);
    mode.current = "unauthorized";
    await vi.advanceTimersByTimeAsync(CADENCE_MS);
    const after = callsFor("squeeze");
    expect(stream.stop).toHaveBeenCalled();
    await vi.advanceTimersByTimeAsync(CADENCE_MS * 3);
    expect(callsFor("squeeze")).toBe(after);
  });

  it("stop 之后不再轮询，也不再响应事件", async () => {
    const { stop, stream, callsFor, handlers } = setup();
    await vi.advanceTimersByTimeAsync(0);
    stop();
    expect(stream.stop).toHaveBeenCalledTimes(1);
    handlers.onBlock!({ name: "squeeze", content_hash: "e".repeat(64), generated_ms: 9 });
    handlers.onStatus!("reconnecting");
    await vi.advanceTimersByTimeAsync(CADENCE_MS * 2);
    expect(callsFor("squeeze")).toBe(1);
  });

  it("SSE 事件哈希相同但生成时刻更新：也要对账（服务端会用 304 带回新时刻）", async () => {
    const { handlers, callsFor } = setup();
    await vi.advanceTimersByTimeAsync(0);
    handlers.onBlock!({
      name: "squeeze",
      content_hash: squeeze.content_hash,
      generated_ms: squeeze.generated_ms + 600_000,
    });
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(2);
  });

  it("在途请求期间到达的 SSE 事件不会被吞掉：在途结束后再拉一次", async () => {
    const { handlers, callsFor, fetchBlockFn } = setup();
    await vi.advanceTimersByTimeAsync(0);
    let release: () => void = () => undefined;
    fetchBlockFn.mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          release = () => {
            resolve({ status: "not_modified" });
          };
        }),
    );
    handlers.onBlock!({ name: "squeeze", content_hash: "a".repeat(64), generated_ms: 5 });
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(2);
    handlers.onBlock!({ name: "squeeze", content_hash: "b".repeat(64), generated_ms: 6 });
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(2);
    release();
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(3);
  });

  it("SSE 断线期间把轮询缩短到 streamDownPollMs，恢复后回到 cadence", async () => {
    const { handlers, callsFor } = setup();
    await vi.advanceTimersByTimeAsync(0);
    handlers.onStatus!("reconnecting");
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(2);
    await vi.advanceTimersByTimeAsync(STREAM_DOWN_MS);
    expect(callsFor("squeeze")).toBe(3);
    await vi.advanceTimersByTimeAsync(STREAM_DOWN_MS);
    expect(callsFor("squeeze")).toBe(4);

    handlers.onStatus!("open");
    await vi.advanceTimersByTimeAsync(0);
    expect(callsFor("squeeze")).toBe(5);
    await vi.advanceTimersByTimeAsync(CADENCE_MS - 1);
    expect(callsFor("squeeze")).toBe(5);
    await vi.advanceTimersByTimeAsync(1);
    expect(callsFor("squeeze")).toBe(6);
  });

  it("浏览器不支持 SSE 时同样按较短间隔轮询", async () => {
    const { handlers, callsFor } = setup();
    await vi.advanceTimersByTimeAsync(0);
    handlers.onStatus!("unsupported");
    await vi.advanceTimersByTimeAsync(STREAM_DOWN_MS);
    expect(callsFor("squeeze")).toBeGreaterThanOrEqual(2);
    await vi.advanceTimersByTimeAsync(STREAM_DOWN_MS);
    expect(callsFor("squeeze")).toBeGreaterThanOrEqual(3);
  });

  describe("订阅范围（各页面只同步自己的块）", () => {
    it("范围外的块：不拉取、不轮询，也不响应它的推送", async () => {
      const { handlers, callsFor } = setup();
      await vi.advanceTimersByTimeAsync(0);
      handlers.onBlock!({ name: "market", content_hash: "c".repeat(64), generated_ms: 3 });
      await vi.advanceTimersByTimeAsync(CADENCE_MS);
      expect(callsFor("market")).toBe(0);
    });

    it("切换范围：新进来的块立刻拉取并开始轮询，离开的块停止轮询与推送响应，SSE 不重连", async () => {
      const { scope, stream, handlers, callsFor, store } = setup();
      await vi.advanceTimersByTimeAsync(0);
      scope.setState(() => ["market"]);
      await vi.advanceTimersByTimeAsync(0);
      expect(callsFor("market")).toBe(1);
      expect(store.getState().market.status).toBe("ready");
      expect(stream.start).toHaveBeenCalledTimes(1);
      expect(stream.stop).not.toHaveBeenCalled();

      await vi.advanceTimersByTimeAsync(market.cadence_s * 1000);
      expect(callsFor("market")).toBe(2);
      handlers.onBlock!({ name: "squeeze", content_hash: "d".repeat(64), generated_ms: 4 });
      await vi.advanceTimersByTimeAsync(CADENCE_MS * 2);
      expect(callsFor("squeeze")).toBe(1);
      expect(callsFor("core")).toBe(1);
    });

    it("回到原来的范围：立刻对账（带 ETag），旧数据在对账完成前不算延迟", async () => {
      const { scope, callsFor, store, fetchBlockFn } = setup();
      await vi.advanceTimersByTimeAsync(0);
      scope.setState(() => ["market"]);
      await vi.advanceTimersByTimeAsync(0);
      const seen: string[] = [];
      store.subscribe(() => seen.push(store.getState().squeeze.status));
      scope.setState(() => ["squeeze", "core"]);
      expect(store.getState().squeeze.status).toBe("loading");
      expect(store.getState().squeeze.envelope).toBe(squeeze);
      await vi.advanceTimersByTimeAsync(0);
      expect(callsFor("squeeze")).toBe(2);
      expect(fetchBlockFn.mock.calls.filter((c) => c[0] === "squeeze").at(-1)![1].etag).not.toBeNull();
      expect(store.getState().squeeze.status).toBe("ready");
      expect(seen).toContain("loading");
      // 离开的块不再轮询。
      await vi.advanceTimersByTimeAsync(market.cadence_s * 1000 * 3);
      expect(callsFor("market")).toBe(1);
    });

    it("范围没有实际变化时什么都不做；SSE 状态变化只补拉范围内的块", async () => {
      const { scope, handlers, callsFor } = setup();
      await vi.advanceTimersByTimeAsync(0);
      scope.setState(() => ["core", "squeeze"]);
      await vi.advanceTimersByTimeAsync(0);
      expect(callsFor("squeeze")).toBe(1);
      handlers.onStatus!("reconnecting");
      await vi.advanceTimersByTimeAsync(0);
      expect(callsFor("squeeze")).toBe(2);
      expect(callsFor("market")).toBe(0);
    });

    it("stop 之后范围再变也不会拉取", async () => {
      const { scope, stop, callsFor } = setup();
      await vi.advanceTimersByTimeAsync(0);
      stop();
      scope.setState(() => ["market"]);
      await vi.advanceTimersByTimeAsync(CADENCE_MS);
      expect(callsFor("market")).toBe(0);
    });
  });
});

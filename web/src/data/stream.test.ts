import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";

import { FakeEventSource } from "../test/fakeEventSource.ts";
import { backoffDelay, createBlockStream } from "./stream.ts";
import type { BlockStreamOptions, StreamStatus } from "./stream.ts";

const BACKOFF = { baseMs: 1000, maxMs: 8000, jitter: 0 };

function setup(overrides: Partial<BlockStreamOptions> = {}) {
  const onBlock = vi.fn();
  const statuses: StreamStatus[] = [];
  const stream = createBlockStream({
    url: "/api/stream",
    onBlock,
    onStatus: (s) => statuses.push(s),
    backoff: BACKOFF,
    eventSourceFactory: (url) => new FakeEventSource(url),
    random: () => 0,
    ...overrides,
  });
  return { stream, onBlock, statuses };
}

beforeEach(() => {
  vi.useFakeTimers();
  FakeEventSource.reset();
});

afterEach(() => {
  vi.useRealTimers();
});

describe("backoffDelay", () => {
  it("指数增长并封顶", () => {
    expect([0, 1, 2, 3, 4, 10].map((n) => backoffDelay(n, BACKOFF, 0))).toEqual([
      1000, 2000, 4000, 8000, 8000, 8000,
    ]);
  });

  it("叠加抖动", () => {
    expect(backoffDelay(1, { ...BACKOFF, jitter: 0.5 }, 1)).toBe(3000);
  });
});

describe("createBlockStream", () => {
  it("连接后把 block 事件交给回调", () => {
    const { stream, onBlock, statuses } = setup();
    stream.start();
    expect(FakeEventSource.last.url).toBe("/api/stream");
    FakeEventSource.last.emitOpen();
    FakeEventSource.last.emit("block", { name: "squeeze", content_hash: "abc", generated_ms: 5 });
    expect(onBlock).toHaveBeenCalledWith({ name: "squeeze", content_hash: "abc", generated_ms: 5 });
    expect(statuses).toEqual(["connecting", "open"]);
  });

  it("price 事件：校验后交给 onPrice，格式不对的丢弃", () => {
    const onPrice = vi.fn();
    const { stream, onBlock } = setup({ onPrice });
    stream.start();
    FakeEventSource.last.emitOpen();
    FakeEventSource.last.emit("price", { symbol: "BTC", price: 97412.5, ts_ms: 1797674400000 });
    FakeEventSource.last.emit("price", { symbol: "BTC", price: -1, ts_ms: 1 });
    FakeEventSource.last.emit("price", "not json");
    expect(onPrice).toHaveBeenCalledExactlyOnceWith({ symbol: "BTC", price: 97412.5, ts_ms: 1797674400000 });
    expect(onBlock).not.toHaveBeenCalled();
  });

  it("没传 onPrice 时 price 事件被忽略；已关闭连接的迟到价格不处理", () => {
    const onPrice = vi.fn();
    const plain = setup();
    plain.stream.start();
    FakeEventSource.last.emit("price", { symbol: "BTC", price: 1, ts_ms: 1 });
    const withPrice = setup({ onPrice });
    withPrice.stream.start();
    const es = FakeEventSource.last;
    withPrice.stream.stop();
    es.emit("price", { symbol: "BTC", price: 1, ts_ms: 1 });
    expect(onPrice).not.toHaveBeenCalled();
  });

  it("忽略 ping 与格式不对的事件", () => {
    const { stream, onBlock } = setup();
    stream.start();
    FakeEventSource.last.emit("ping", {});
    FakeEventSource.last.emit("block", "not json");
    FakeEventSource.last.emit("block", { name: 1 });
    expect(onBlock).not.toHaveBeenCalled();
  });

  it("断线后按指数退避重连，连上后重置退避", () => {
    const { stream, statuses } = setup();
    stream.start();
    FakeEventSource.last.emitError();
    expect(FakeEventSource.instances[0]!.closed).toBe(true);
    expect(statuses.at(-1)).toBe("reconnecting");

    vi.advanceTimersByTime(999);
    expect(FakeEventSource.instances).toHaveLength(1);
    vi.advanceTimersByTime(1);
    expect(FakeEventSource.instances).toHaveLength(2);

    FakeEventSource.last.emitError();
    vi.advanceTimersByTime(1999);
    expect(FakeEventSource.instances).toHaveLength(2);
    vi.advanceTimersByTime(1);
    expect(FakeEventSource.instances).toHaveLength(3);

    FakeEventSource.last.emitOpen();
    expect(statuses.at(-1)).toBe("open");
    FakeEventSource.last.emitError();
    vi.advanceTimersByTime(1000);
    expect(FakeEventSource.instances).toHaveLength(4);
  });

  it("stop 关闭连接并取消待重连", () => {
    const { stream, statuses } = setup();
    stream.start();
    FakeEventSource.last.emitError();
    stream.stop();
    vi.advanceTimersByTime(60_000);
    expect(FakeEventSource.instances).toHaveLength(1);
    expect(statuses.at(-1)).toBe("closed");
  });

  it("重复 start 不会开两条连接；已关闭连接的迟到事件被忽略", () => {
    const { stream, onBlock } = setup();
    stream.start();
    stream.start();
    expect(FakeEventSource.instances).toHaveLength(1);
    const first = FakeEventSource.last;
    stream.stop();
    first.emit("block", { name: "squeeze", content_hash: "abc", generated_ms: 5 });
    first.emitError();
    expect(onBlock).not.toHaveBeenCalled();
    vi.advanceTimersByTime(60_000);
    expect(FakeEventSource.instances).toHaveLength(1);
  });

  it("浏览器不支持 EventSource 时保持 unsupported，由轮询兜底", () => {
    const { stream, statuses } = setup({
      eventSourceFactory: () => {
        throw new Error("EventSource is not defined");
      },
    });
    stream.start();
    expect(statuses).toEqual(["connecting", "unsupported"]);
  });

  it("把 ping 里的服务端时间交给 onPing；格式不对的 ping 被忽略", () => {
    const onPing = vi.fn();
    const { stream } = setup({ onPing });
    stream.start();
    FakeEventSource.last.emitOpen();
    FakeEventSource.last.emit("ping", { ts_ms: 1_797_674_400_000 });
    FakeEventSource.last.emit("ping", {});
    FakeEventSource.last.emit("ping", "not json");
    expect(onPing).toHaveBeenCalledTimes(1);
    expect(onPing).toHaveBeenCalledWith(1_797_674_400_000);
  });
});

import { describe, expect, it, vi } from "vitest";

import type { EnvelopeByBlock, SentinelEvent } from "../../../contract/index.ts";
import { createBlockStore } from "../../../data/blockStore.ts";
import type { FetchBlockFn } from "../../../data/blockStore.ts";
import { createStore } from "../../../lib/store.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { EMPTY_TRACK } from "./sentinelModel.ts";
import type { TrackState } from "./sentinelModel.ts";
import { watchSentinels } from "./useSentinelWatch.ts";

const NOW = 1_797_674_460_000;
const sentinels = blockFixture("sentinels");
const OLD = sentinels.payload.events.slice(0, 3);

function made(n: number, ageMs: number): SentinelEvent {
  return { ...OLD[0]!, id: `watch${String(n).padStart(11, "0")}`, ts_ms: NOW - ageMs, severity: "warn" };
}

function envelope(events: readonly SentinelEvent[]): EnvelopeByBlock["sentinels"] {
  return { ...sentinels, payload: { ...sentinels.payload, events: [...events] } };
}

/** 可以手动放行的块接口：每次请求都等测试给出这一轮的事件。 */
function gatedStore() {
  const waiting: ((events: readonly SentinelEvent[]) => void)[] = [];
  let round = 0;
  const fetchBlockFn = vi.fn(
    () =>
      new Promise((resolve) => {
        waiting.push((events) => {
          round += 1;
          resolve({ status: "ok", envelope: envelope(events), etag: `"r${round}"` });
        });
      }),
  ) as unknown as FetchBlockFn;
  const blockStore = createBlockStore({ fetchBlockFn, nowMs: () => NOW });
  const reply = (events: readonly SentinelEvent[]): void => {
    waiting.shift()!(events);
  };
  return { blockStore, reply };
}

describe("watchSentinels · 回到终端页（评审 U-2）", () => {
  it("对账还没回来时不拿离开前的旧数据当基线：离开期间产生的事件不高亮、不提醒", async () => {
    const { blockStore, reply } = gatedStore();
    const first = blockStore.refresh("sentinels");
    reply(OLD);
    await first; // 离开终端页之前：块里是这 3 条

    const away = [made(1, 120_000), made(2, 90_000)]; // 人在妖币页期间产生的两条，时刻并不旧
    const back = blockStore.refresh("sentinels", { resume: true }); // 切回来：先对账
    expect(blockStore.getState().sentinels.status).toBe("loading");
    expect(blockStore.getState().sentinels.envelope?.payload.events).toHaveLength(3);

    const track = createStore<TrackState>(EMPTY_TRACK);
    const onFresh = vi.fn();
    const stop = watchSentinels({ blockStore, nowMs: () => NOW, track, onFresh });
    expect(track.getState().seen).toBeNull(); // 旧信封不建基线

    reply([...away, ...OLD]);
    await back;
    expect(track.getState().seen?.size).toBe(5); // 对账后的第一份数据才是基线
    expect(onFresh).not.toHaveBeenCalled();
    expect(track.getState().freshUntil.size).toBe(0);

    const next = blockStore.refresh("sentinels");
    const live = made(3, 5_000);
    reply([live, ...away, ...OLD]);
    await next;
    expect(onFresh).toHaveBeenCalledTimes(1);
    expect(onFresh).toHaveBeenCalledWith([live]);
    stop();
  });

  it("先挂载、后开始对账（真实页面里的顺序）：对账一开始就把刚建的基线作废", async () => {
    const { blockStore, reply } = gatedStore();
    const first = blockStore.refresh("sentinels");
    reply(OLD);
    await first;

    // 路由先把终端页的组件挂上（这时块还是 ready、留着离开前的 3 条），订阅范围随后才切回来。
    const track = createStore<TrackState>(EMPTY_TRACK);
    const onFresh = vi.fn();
    const stop = watchSentinels({ blockStore, nowMs: () => NOW, track, onFresh });
    expect(track.getState().seen?.size).toBe(3);

    const back = blockStore.refresh("sentinels", { resume: true });
    expect(blockStore.getState().sentinels.status).toBe("loading");
    expect(track.getState().seen).toBeNull();

    reply([made(1, 120_000), made(2, 90_000), ...OLD]); // 离开期间产生的两条
    await back;
    expect(track.getState().seen?.size).toBe(5);
    expect(onFresh).not.toHaveBeenCalled();
    expect(track.getState().freshUntil.size).toBe(0);
    stop();
  });

  it("对账回来内容没变（304）：基线照样重建，之后的新事件照常回调", async () => {
    const waiting: ((value: unknown) => void)[] = [];
    const fetchBlockFn = vi.fn(
      () =>
        new Promise((resolve) => {
          waiting.push(resolve);
        }),
    ) as unknown as FetchBlockFn;
    const blockStore = createBlockStore({ fetchBlockFn, nowMs: () => NOW });
    const first = blockStore.refresh("sentinels");
    waiting.shift()!({ status: "ok", envelope: envelope(OLD), etag: '"a"' });
    await first;
    const track = createStore<TrackState>(EMPTY_TRACK);
    const onFresh = vi.fn();
    const stop = watchSentinels({ blockStore, nowMs: () => NOW, track, onFresh });

    const back = blockStore.refresh("sentinels", { resume: true });
    expect(track.getState().seen).toBeNull();
    waiting.shift()!({ status: "not_modified", generatedMs: null });
    await back;
    expect(track.getState().seen?.size).toBe(3);

    const next = blockStore.refresh("sentinels");
    const live = made(9, 2_000);
    waiting.shift()!({ status: "ok", envelope: envelope([live, ...OLD]), etag: '"b"' });
    await next;
    expect(onFresh).toHaveBeenCalledWith([live]);
    stop();
  });

  it("回来那次对账失败（刚醒来网络还没通）：不拿旧数据当基线，等真正对上账，离开期间的事件仍不提醒", async () => {
    const waiting: ((value: unknown) => void)[] = [];
    const fetchBlockFn = vi.fn(
      () =>
        new Promise((resolve) => {
          waiting.push(resolve);
        }),
    ) as unknown as FetchBlockFn;
    const blockStore = createBlockStore({ fetchBlockFn, nowMs: () => NOW });
    const first = blockStore.refresh("sentinels");
    waiting.shift()!({ status: "ok", envelope: envelope(OLD), etag: '"a"' });
    await first;
    const track = createStore<TrackState>(EMPTY_TRACK);
    const onFresh = vi.fn();
    const stop = watchSentinels({ blockStore, nowMs: () => NOW, track, onFresh });

    const back = blockStore.refresh("sentinels", { resume: true });
    waiting.shift()!(Promise.reject(new Error("offline")));
    await back;
    expect(blockStore.getState().sentinels).toMatchObject({ status: "ready", error: expect.any(String) as string });
    expect(track.getState().seen).toBeNull();

    const retry = blockStore.refresh("sentinels");
    waiting.shift()!({ status: "ok", envelope: envelope([made(1, 120_000), ...OLD]), etag: '"b"' });
    await retry;
    expect(onFresh).not.toHaveBeenCalled();
    expect(track.getState().seen?.size).toBe(4);
    stop();
  });

  it("一直在看、只是有一次没拉到：基线不动，恢复后的新事件照常提醒", async () => {
    const waiting: ((value: unknown) => void)[] = [];
    const fetchBlockFn = vi.fn(
      () =>
        new Promise((resolve) => {
          waiting.push(resolve);
        }),
    ) as unknown as FetchBlockFn;
    const blockStore = createBlockStore({ fetchBlockFn, nowMs: () => NOW });
    const track = createStore<TrackState>(EMPTY_TRACK);
    const onFresh = vi.fn();
    const stop = watchSentinels({ blockStore, nowMs: () => NOW, track, onFresh });
    const first = blockStore.refresh("sentinels");
    waiting.shift()!({ status: "ok", envelope: envelope(OLD), etag: '"a"' });
    await first;
    const failed = blockStore.refresh("sentinels");
    waiting.shift()!(Promise.reject(new Error("offline")));
    await failed;
    const next = blockStore.refresh("sentinels");
    const live = made(1, 5_000);
    waiting.shift()!({ status: "ok", envelope: envelope([live, ...OLD]), etag: '"b"' });
    await next;
    expect(onFresh).toHaveBeenCalledWith([live]);
    stop();
  });

  it("停在终端页时照常：已有数据直接当基线，之后的新事件回调一次", async () => {
    const { blockStore, reply } = gatedStore();
    const first = blockStore.refresh("sentinels");
    reply(OLD);
    await first;
    const track = createStore<TrackState>(EMPTY_TRACK);
    const onFresh = vi.fn();
    const stop = watchSentinels({ blockStore, nowMs: () => NOW, track, onFresh });
    expect(track.getState().seen?.size).toBe(3);

    const next = blockStore.refresh("sentinels");
    reply([made(1, 1_000), made(2, 3_600_000), ...OLD]); // 第二条是补算出来的历史事件（评审 S-03）
    await next;
    expect(onFresh).toHaveBeenCalledTimes(1);
    expect(onFresh.mock.calls[0]![0]).toHaveLength(1);
    expect(track.getState().seen?.size).toBe(5);
    stop();
  });
});

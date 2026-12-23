import { describe, expect, it, vi } from "vitest";

import type { SentinelEvent } from "../../contract/index.ts";
import { createBlockStore } from "../../data/blockStore.ts";
import type { FetchBlockFn } from "../../data/blockStore.ts";
import type { FetchSnapshotFn } from "../../data/history.ts";
import { createReplayStore } from "../../data/replayStore.ts";
import { createStore } from "../../lib/store.ts";
import { blockFixture } from "../../test/fixtures.ts";
import { EMPTY_TRACK } from "../terminal/sentinels/sentinelModel.ts";
import type { TrackState } from "../terminal/sentinels/sentinelModel.ts";
import { watchSentinels } from "../terminal/sentinels/useSentinelWatch.ts";

const T0 = 1_797_674_460_000;
const STEP = 5 * 60_000;
const sentinels = blockFixture("sentinels");

/** 每个时刻都刚好有一条一分钟前触发的警告级事件：不加处理的话每走一格都会被当成新事件。 */
function eventsAt(atMs: number): SentinelEvent[] {
  const recent = [0, 1, 2].map((k) => atMs - 60_000 - k * STEP);
  return recent.map((tsMs) => ({
    ...sentinels.payload.events[0]!,
    id: `at${String(tsMs).padStart(14, "0")}`,
    ts_ms: tsMs,
    severity: "warn" as const,
  }));
}

const envelopeAt = (atMs: number) => ({
  ...sentinels,
  generated_ms: atMs,
  payload: { ...sentinels.payload, events: eventsAt(atMs) },
});

describe("回放与哨兵提醒", () => {
  it("往后走一格带出来的事件不算新事件：不高亮、不提醒", async () => {
    const fetchSnapshotFn = vi.fn((_name: string, atMs: number) =>
      Promise.resolve({
        status: "ok",
        envelope: envelopeAt(atMs),
        snapshot: { generatedMs: atMs, lastSeenMs: atMs },
      }),
    ) as unknown as FetchSnapshotFn;
    const blockStore = createReplayStore({ atMs: T0, fetchSnapshotFn });
    let nowMs = T0;
    const track = createStore<TrackState>(EMPTY_TRACK);
    const onFresh = vi.fn();
    const stop = watchSentinels({ blockStore, nowMs: () => nowMs, track, onFresh });
    await blockStore.refresh("sentinels");
    for (const at of [T0 + STEP, T0 + 2 * STEP, T0 - STEP]) {
      nowMs = at;
      blockStore.moveTo(at);
      await blockStore.refresh("sentinels");
      expect(blockStore.getState().sentinels.envelope!.payload.events).toHaveLength(3);
    }
    expect(onFresh).not.toHaveBeenCalled();
    expect(track.getState().freshUntil.size).toBe(0);
    stop();
  });

  it("对照：同样的内容走实时存储，新事件照常提醒（说明上一条不是因为事件不够新）", async () => {
    let at = T0;
    const fetchBlockFn = vi.fn(() =>
      Promise.resolve({ status: "ok", envelope: envelopeAt(at), etag: `"${at}"` }),
    ) as unknown as FetchBlockFn;
    const blockStore = createBlockStore({ fetchBlockFn, nowMs: () => at });
    const track = createStore<TrackState>(EMPTY_TRACK);
    const onFresh = vi.fn();
    const stop = watchSentinels({ blockStore, nowMs: () => at, track, onFresh });
    await blockStore.refresh("sentinels");
    at = T0 + STEP;
    await blockStore.refresh("sentinels");
    expect(onFresh).toHaveBeenCalledTimes(1);
    stop();
  });
});

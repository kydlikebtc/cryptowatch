import { describe, expect, it } from "vitest";

import type { BlockName, EnvelopeByBlock } from "../contract/index.ts";
import { blockFixture } from "../test/fixtures.ts";
import type { FetchSnapshotResult } from "./history.ts";
import { createSnapshotCache } from "./snapshotCache.ts";

const T0 = 1_797_674_400_000;
const MIN = 60_000;
const NOW = T0 + 24 * 60 * MIN;

function snap(generatedMs: number, lastSeenMs = generatedMs): FetchSnapshotResult<BlockName> {
  const envelope: EnvelopeByBlock[BlockName] = { ...blockFixture("market"), generated_ms: generatedMs };
  return { status: "ok", envelope, snapshot: { generatedMs, lastSeenMs } };
}

function setup(nowMs = NOW, perBlock = 3) {
  return createSnapshotCache({ nowMs: () => nowMs, perBlock });
}

describe("createSnapshotCache", () => {
  it("同一份快照覆盖从生成到取它的那一刻：区间内的时刻都不用再取，区间外的要取", () => {
    const cache = setup();
    const reply = snap(T0, T0 + 4 * MIN);
    cache.put("market", T0 + 10 * MIN, reply);
    for (const at of [T0, T0 + 3 * MIN, T0 + 10 * MIN]) expect(cache.get("market", at)).toBe(reply);
    expect(cache.get("market", T0 - 1)).toBeNull();
    expect(cache.get("market", T0 + 10 * MIN + 1)).toBeNull();
    expect(cache.get("range", T0)).toBeNull();
  });

  it("最后确认晚于取它的时刻（内容一直没变）：一直沿用到最后确认", () => {
    const cache = setup();
    const reply = snap(T0, T0 + 60 * MIN);
    cache.put("market", T0 + 10 * MIN, reply);
    expect(cache.get("market", T0 + 55 * MIN)).toBe(reply);
  });

  it("该时刻没有快照：更早的时刻也不会有", () => {
    const cache = setup();
    const none = { status: "no_snapshot" } as const;
    cache.put("score", T0, none);
    expect(cache.get("score", T0 - 60 * MIN)).toBe(none);
    expect(cache.get("score", T0 + 1)).toBeNull();
  });

  it("离现在太近的时刻，后面还可能有快照补进来：只认已经确认过的那一段", () => {
    const cache = setup(T0 + 11 * MIN);
    cache.put("market", T0 + 10 * MIN, snap(T0, T0 + 9 * MIN));
    expect(cache.get("market", T0 + 9 * MIN)).not.toBeNull();
    expect(cache.get("market", T0 + 10 * MIN)).toBeNull();
    cache.put("score", T0 + 10 * MIN, { status: "no_snapshot" });
    expect(cache.get("score", T0 + 10 * MIN)).toBeNull();
  });

  it("每块只留最近用过的几份", () => {
    const cache = setup();
    const at = (n: number) => T0 + n * 10 * MIN;
    for (const n of [0, 1, 2]) cache.put("market", at(n), snap(at(n)));
    expect(cache.get("market", at(0))).not.toBeNull(); // 用过一次，变成最近的
    cache.put("market", at(3), snap(at(3)));
    expect(cache.get("market", at(0))).not.toBeNull();
    expect(cache.get("market", at(1))).toBeNull();
  });

  it("clear 之后什么都不剩", () => {
    const cache = setup();
    cache.put("market", T0, snap(T0));
    cache.clear();
    expect(cache.get("market", T0)).toBeNull();
  });
});

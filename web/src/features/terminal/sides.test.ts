import { describe, expect, it } from "vitest";

import { blockFixture } from "../../test/fixtures.ts";
import type { BlockView } from "./blockMeta.ts";
import { sideNotices } from "./sides.ts";

const NOW = 1_797_674_400_000;
const MIN = 60_000;

/** 内容生成于 generatedAgoMs 之前；confirmedAgoMs 只有回放才给。 */
function view<N extends "ladder" | "chain_ladder">(
  name: N,
  level: BlockView<N>["level"],
  generatedAgoMs: number,
  confirmedAgoMs?: number,
): BlockView<N> {
  const envelope = { ...blockFixture(name), generated_ms: NOW - generatedAgoMs };
  const confirmedMs = confirmedAgoMs === undefined ? undefined : NOW - confirmedAgoMs;
  const state = { status: "ready", envelope, error: null, fetchedAtMs: NOW, refreshing: false, confirmedMs } as const;
  return { state, payload: envelope.payload, level, nowMs: NOW };
}

describe("sideNotices · 单独过期的一侧写「最后更新于」", () => {
  const market = view("ladder", "fresh", 30_000);
  const texts = (chain: BlockView<"chain_ladder">) =>
    sideNotices({ market, chain }, "对应条目已压暗。", false).map((notice) => notice.text);

  it("实时：信封的生成时刻就是最后更新的时刻", () => {
    expect(texts(view("chain_ladder", "stale", 5 * MIN))).toEqual([
      "链上侧数据过期（最后更新于 5 分钟前），对应条目已压暗。",
    ]);
  });

  it("回放：按当时最后一次确认的时刻，不按内容的生成时刻", () => {
    expect(texts(view("chain_ladder", "stale", 50 * MIN, 5 * MIN))).toEqual([
      "链上侧数据过期（最后更新于 5 分钟前），对应条目已压暗。",
    ]);
  });
});

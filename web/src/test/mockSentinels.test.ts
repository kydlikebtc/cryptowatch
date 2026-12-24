import { describe, expect, it } from "vitest";

import { createSentinelFeed } from "../../mock/mockSentinels.ts";
import type { SentinelsPayload } from "../../mock/mockSentinels.ts";
import { MAX_BLOCK_EVENTS, MAX_IMPORTANT_EVENTS, SentinelsBlockSchema } from "../contract/index.ts";
import { rawFixture } from "./fixtures.ts";

/** dev:mock 的假哨兵：冒出来的事件必须过得了契约校验，否则本机看到的会是「数据格式不符」而不是哨兵流。 */
const BASE = (rawFixture("sentinels") as { payload: SentinelsPayload; content_hash: string }).payload;
const START = 1_800_000_000_000;
const feed = createSentinelFeed({ startMs: START, intervalMs: 20_000 });

describe("mock · 定时冒出的哨兵事件", () => {
  it("事件条数只由「现在」决定：每过一个间隔多一条", () => {
    expect(feed.count(START - 1)).toBe(0);
    expect(feed.count(START + 19_999)).toBe(0);
    expect(feed.count(START + 20_000)).toBe(1);
    expect(feed.count(START + 61_000)).toBe(3);
  });

  it("并入后的 payload 符合契约：最新在前、id 唯一、类别计数同步增加", () => {
    const merged = feed.merge(BASE, START + 61_000);
    const block = SentinelsBlockSchema.parse(merged);
    expect(block.events).toHaveLength(BASE.events.length + 3);
    expect(block.events.slice(0, 3).map((event) => event.ts_ms)).toEqual([START + 60_000, START + 40_000, START + 20_000]);
    expect(new Set(block.events.map((event) => event.id)).size).toBe(block.events.length);
    const total = (payload: SentinelsPayload): number => payload.counts_24h.reduce((sum, entry) => sum + entry.n, 0);
    expect(total(merged)).toBe(total(BASE) + 3);
  });

  it("重要事件（warn 以上）同步并入 important，总数一起加", () => {
    const merged = SentinelsBlockSchema.parse(feed.merge(BASE, START + 61_000));
    const fresh = merged.important.filter((event) => event.ts_ms > START);
    expect(fresh.map((event) => event.severity)).toEqual(["alert", "warn"]);
    expect(fresh.map((event) => event.id)).toEqual(
      merged.events.slice(0, 3).filter((event) => event.severity !== "info").map((event) => event.id),
    );
    expect(merged.important).toHaveLength(BASE.important.length + 2);
    expect(merged.important_n_24h).toBe((BASE.important_n_24h ?? 0) + 2);
  });

  it("同一时刻算两次结果完全相同（id 稳定，页面不会把旧事件当成新的）", () => {
    expect(feed.merge(BASE, START + 100_000)).toEqual(feed.merge(BASE, START + 100_000));
  });

  it("跑得再久，块里也不超过 40 条、重要事件不超过 60 条，且每条都合法", () => {
    const merged = feed.merge(BASE, START + 20_000 * 500);
    const block = SentinelsBlockSchema.parse(merged);
    expect(block.events).toHaveLength(MAX_BLOCK_EVENTS);
    expect(block.events[0]!.ts_ms).toBe(START + 20_000 * 500);
    expect(block.important).toHaveLength(MAX_IMPORTANT_EVENTS);
    expect(new Set(block.important.map((event) => event.id)).size).toBe(MAX_IMPORTANT_EVENTS);
    expect(block.important_n_24h).toBeGreaterThan(MAX_IMPORTANT_EVENTS);
    const sum = block.counts_24h.reduce((acc, entry) => acc + entry.n, 0);
    expect(sum).toBe(BASE.counts_24h.reduce((acc, entry) => acc + entry.n, 0) + 500);
  });

  it("内容哈希跟着条数变；一条都没有时保持夹具的哈希", () => {
    expect(feed.hash("abc", START)).toBe("abc");
    const one = feed.hash("abc", START + 20_000);
    expect(one).toMatch(/^[0-9a-f]{64}$/);
    expect(feed.hash("abc", START + 39_000)).toBe(one);
    expect(feed.hash("abc", START + 40_000)).not.toBe(one);
  });

  it("间隔为 0 时不产生事件", () => {
    const off = createSentinelFeed({ startMs: START, intervalMs: 0 });
    expect(off.count(START + 1_000_000)).toBe(0);
    expect(off.merge(BASE, START + 1_000_000).events).toEqual(BASE.events);
  });
});

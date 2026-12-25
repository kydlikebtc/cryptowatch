import { describe, expect, it } from "vitest";

import type { SentinelEvent, SentinelsBlock } from "../../../contract/index.ts";
import { blockFixture } from "../../../test/fixtures.ts";
import { CHAIN_CONTEXT, mergeSentinels } from "./mergeSentinels.ts";

const market = blockFixture("sentinels").payload;
const chain = blockFixture("chain_sentinels").payload;

function event(id: string, tsMs: number, patch: Partial<SentinelEvent> = {}): SentinelEvent {
  return { ...market.events[0]!, id: id.padStart(16, "0"), ts_ms: tsMs, ...patch };
}

function block(events: readonly SentinelEvent[], patch: Partial<SentinelsBlock> = {}): SentinelsBlock {
  return { ...market, events: [...events], ...patch };
}

const ids = (events: readonly SentinelEvent[]) => events.map((e) => e.id.replace(/^0+/, ""));

describe("mergeSentinels · 两路哨兵事件合成一条流", () => {
  it("时间降序，同刻按 id 升序（与服务端的顺序一致）", () => {
    const merged = mergeSentinels(
      block([event("a3", 300), event("a1", 100)]),
      block([event("b3", 300), event("b2", 200)]),
    )!;
    expect(ids(merged.events)).toEqual(["a3", "b3", "b2", "a1"]);
  });

  it("按 id 去重：两边都有的只留一条，保留行情侧那份", () => {
    const merged = mergeSentinels(
      block([event("d1", 100, { title: "行情侧" })]),
      block([event("d1", 100, { title: "链上侧" }), event("d2", 90)]),
    )!;
    expect(ids(merged.events)).toEqual(["d1", "d2"]);
    expect(merged.events[0]!.title).toBe("行情侧");
  });

  it("样例的两块：事件一条不丢，类别计数逐类相加、顺序不变", () => {
    const merged = mergeSentinels(market, chain)!;
    expect(merged.events).toHaveLength(market.events.length + chain.events.length);
    const times = merged.events.map((e) => e.ts_ms);
    expect(times).toEqual([...times].sort((a, b) => b - a));
    expect(merged.counts_24h.map((c) => [c.name, c.n])).toEqual([
      ["结构", 3],
      ["行情", 32],
      ["衍生品", 0],
      ["持仓", 15],
      ["期权", 1],
      ["系统", 0],
    ]);
    expect(merged.ruleVersions).toEqual([market.rule_version, chain.rule_version]);
  });

  it("只有一侧有的类别也保留", () => {
    const merged = mergeSentinels(
      block([], { counts_24h: [{ cat: "structure", name: "结构", n: 2 }] }),
      block([], { counts_24h: [{ cat: "system", name: "系统", n: 1 }] }),
    )!;
    expect(merged.counts_24h.map((c) => c.cat)).toEqual(["structure", "system"]);
  });

  it("只有一块时只用那一块；都没有为 null", () => {
    expect(mergeSentinels(market, null)).toEqual({
      events: market.events,
      counts_24h: market.counts_24h,
      ruleVersions: [market.rule_version],
      important: { events: market.important, total: market.important_n_24h, unknown: [] },
    });
    expect(mergeSentinels(null, chain)!.events).toHaveLength(chain.events.length);
    expect(mergeSentinels(null, chain)!.ruleVersions).toEqual([chain.rule_version]);
    expect(mergeSentinels(null, null)).toBeNull();
  });

  it("链上事件触发时附上的箱体状态原样显示；没附上的写明是触发时没有，行情侧缺失的保持缺失", () => {
    const merged = mergeSentinels(
      block([event("m1", 2, { context: null })]),
      block([event("c1", 1, { context: null }), event("c2", 0, { context: "4H 箱体内，位于上沿附近" })]),
    )!;
    expect(merged.events.map((e) => e.context)).toEqual([null, CHAIN_CONTEXT, "4H 箱体内，位于上沿附近"]);
  });

  it("重要清单：两侧合并去重、时间降序，总数是两侧之和（含没列出的）", () => {
    const merged = mergeSentinels(
      block([], { important: [event("a3", 300), event("d1", 100, { title: "行情侧" })], important_n_24h: 2 }),
      block([], { important: [event("b2", 200), event("d1", 100, { title: "链上侧" })], important_n_24h: 70 }),
    )!;
    expect(ids(merged.important!.events)).toEqual(["a3", "b2", "d1"]);
    expect(merged.important!.events.at(-1)!.title).toBe("行情侧");
    expect(merged.important).toMatchObject({ total: 72, unknown: [] });
  });

  it("重要清单里的链上事件同样写明没有附上", () => {
    const merged = mergeSentinels(null, block([], { important: [event("c1", 1, { context: null })], important_n_24h: 1 }))!;
    expect(merged.important!.events[0]!.context).toBe(CHAIN_CONTEXT);
  });

  it("旧快照没有这份清单：两侧都没有为 null（不是 0 条）；只有一侧没有时写明是哪一侧", () => {
    const old = block([event("a1", 1)], { important: [], important_n_24h: null });
    const known = block([], { important: [event("c1", 1)], important_n_24h: 1 });
    expect(mergeSentinels(old, old)!.important).toBeNull();
    expect(mergeSentinels(old, null)!.important).toBeNull();
    expect(mergeSentinels(old, known)!.important).toMatchObject({ total: 1, unknown: ["market"] });
    expect(mergeSentinels(known, old)!.important).toMatchObject({ total: 1, unknown: ["chain"] });
  });

  it("不改输入", () => {
    const before = JSON.stringify([market, chain]);
    mergeSentinels(market, chain);
    expect(JSON.stringify([market, chain])).toBe(before);
  });
});

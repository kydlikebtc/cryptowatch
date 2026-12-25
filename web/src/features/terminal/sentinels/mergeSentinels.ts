import type { CatCount, SentinelEvent, SentinelsBlock } from "../../../contract/index.ts";
import type { SourceSide } from "../sides.ts";

/**
 * 行情侧（sentinels）与链上侧（chain_sentinels）两路哨兵事件合成一条流。纯函数，不改输入。
 */
export interface MergedSentinels {
  /** 按 id 去重，时间降序、同刻按 id 升序（与服务端每块自己的顺序一致）。 */
  readonly events: readonly SentinelEvent[];
  /** 近 24 小时计数，逐类相加；类别顺序以先出现的为准。 */
  readonly counts_24h: readonly CatCount[];
  /** 各块的规则版本，行情侧在前。 */
  readonly ruleVersions: readonly string[];
  /** 近 24 小时的重要事件；在场的各侧都没有这份清单（旧快照）时为 null，不能当成 0 条。 */
  readonly important: ImportantList | null;
}

/** 近 24 小时的重要事件（「注意」及以上）。 */
export interface ImportantList {
  /** 去重与排序同 events。 */
  readonly events: readonly SentinelEvent[];
  /** 一共多少条，含每侧超出上限没列出的。 */
  readonly total: number;
  /** 在场却没有这份清单的一侧（旧快照）。 */
  readonly unknown: readonly SourceSide[];
}

/**
 * 链上事件在触发时附上行情侧最近一轮的上下文句，写入后不回改。没有附上的（那时取不到或已过期、
 * 或是以前不带上下文时留下的事件）为 null；事件条目把 null 一律写成「箱体状态暂不可用」，说的是
 * 现在，对这些事件不准确，所以在合并时换成「触发时」的说法。
 */
export const CHAIN_CONTEXT = "触发时没有附上箱体状态";

function newestFirst(a: SentinelEvent, b: SentinelEvent): number {
  if (a.ts_ms !== b.ts_ms) return b.ts_ms - a.ts_ms;
  return a.id < b.id ? -1 : 1;
}

function sumCounts(counts: readonly CatCount[]): readonly CatCount[] {
  const byCat = new Map<string, CatCount>();
  for (const count of counts) {
    const before = byCat.get(count.cat);
    byCat.set(count.cat, before === undefined ? count : { ...before, n: before.n + count.n });
  }
  return [...byCat.values()];
}

/** 两侧的事件合成一条：链上事件没附上下文的写明、按 id 去重、最新在前。 */
function mergeEvents(market: readonly SentinelEvent[], chain: readonly SentinelEvent[]): readonly SentinelEvent[] {
  const chainEvents = chain.map((event) => ({ ...event, context: event.context ?? CHAIN_CONTEXT }));
  // 行情侧放在后面写入：同一个 id 两边都有时留行情侧那份（带箱体状态）。
  const unique = new Map([...chainEvents, ...market].map((event) => [event.id, event]));
  return [...unique.values()].sort(newestFirst);
}

function mergeImportant(market: SentinelsBlock | null, chain: SentinelsBlock | null): ImportantList | null {
  const sides = [
    { side: "market" as const, block: market },
    { side: "chain" as const, block: chain },
  ];
  const present = sides.flatMap(({ side, block }) => (block === null ? [] : [{ side, n: block.important_n_24h }]));
  const known = present.flatMap(({ n }) => (n === null ? [] : [n]));
  if (known.length === 0) return null;
  return {
    events: mergeEvents(market?.important ?? [], chain?.important ?? []),
    total: known.reduce((sum, n) => sum + n, 0),
    unknown: present.filter(({ n }) => n === null).map(({ side }) => side),
  };
}

export function mergeSentinels(market: SentinelsBlock | null, chain: SentinelsBlock | null): MergedSentinels | null {
  const blocks = [market, chain].filter((block) => block !== null);
  if (blocks.length === 0) return null;
  return {
    events: mergeEvents(market?.events ?? [], chain?.events ?? []),
    counts_24h: sumCounts(blocks.flatMap((block) => block.counts_24h)),
    ruleVersions: blocks.map((block) => block.rule_version),
    important: mergeImportant(market, chain),
  };
}

import type { CatCount, SentinelEvent, SentinelsBlock } from "../../../contract/index.ts";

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
}

/**
 * 链上事件的上下文行按契约恒为 null，意思是「不带」，不是「取不到」。事件条目把 null 一律写成
 * 「箱体状态暂不可用」，对链上事件是误导，所以在合并时换成明确的说法。
 */
export const CHAIN_CONTEXT = "持仓与清算事件，不带箱体状态";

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

export function mergeSentinels(market: SentinelsBlock | null, chain: SentinelsBlock | null): MergedSentinels | null {
  const blocks = [market, chain].filter((block) => block !== null);
  if (blocks.length === 0) return null;
  const chainEvents = (chain?.events ?? []).map((event) => ({ ...event, context: event.context ?? CHAIN_CONTEXT }));
  // 行情侧放在后面写入：同一个 id 两边都有时留行情侧那份（带箱体状态）。
  const unique = new Map([...chainEvents, ...(market?.events ?? [])].map((event) => [event.id, event]));
  return {
    events: [...unique.values()].sort(newestFirst),
    counts_24h: sumCounts(blocks.flatMap((block) => block.counts_24h)),
    ruleVersions: blocks.map((block) => block.rule_version),
  };
}

import type { BlockName } from "../contract/index.ts";
import type { FetchSnapshotResult } from "./history.ts";

type Result = FetchSnapshotResult<BlockName>;

/** 每块留多少份。一格一格来回看时够用；大块（一份几百 KB）也不至于占满内存。 */
const DEFAULT_PER_BLOCK = 24;
/** 离现在不到这么久的时刻，归档里还可能补进来更新的快照，结果不能沿用。 */
const SETTLED_MS = 5 * 60_000;

interface Entry {
  /** 这份结果对 `[fromMs, toMs]` 里的任何时刻都成立。 */
  readonly fromMs: number;
  readonly toMs: number;
  readonly result: Result;
}

export interface SnapshotCache {
  /** 已知的、对 atMs 同样成立的结果；没有为 null。 */
  readonly get: (name: BlockName, atMs: number) => Result | null;
  readonly put: (name: BlockName, atMs: number, result: Result) => void;
  readonly clear: () => void;
}

export interface SnapshotCacheOptions {
  readonly nowMs: () => number;
  readonly perBlock?: number;
}

/**
 * 归档只增不改，取到的又是「不晚于 at 的最近一份」：所以从它生成起到 at（或到它最后一次被确认）为止，
 * 看哪一刻都是同一份；没有快照的，更早的时刻也不会有。推不出沿用区间的返回 null。
 */
function entryOf(atMs: number, result: Result, settled: boolean): Entry | null {
  if (result.status === "no_snapshot") return settled ? { fromMs: 0, toMs: atMs, result } : null;
  const { generatedMs, lastSeenMs } = result.snapshot;
  return { fromMs: generatedMs, toMs: settled ? Math.max(atMs, lastSeenMs) : lastSeenMs, result };
}

/** 回放快照的小缓存：来回走同几格、或一份快照跨好几格时不重复请求。每块各自按最近使用淘汰。 */
export function createSnapshotCache(options: SnapshotCacheOptions): SnapshotCache {
  const { nowMs, perBlock = DEFAULT_PER_BLOCK } = options;
  /** 每块的条目，最近用过的排最后。 */
  const blocks = new Map<BlockName, readonly Entry[]>();
  const remember = (name: BlockName, entry: Entry): void => {
    const others = (blocks.get(name) ?? []).filter((known) => known !== entry);
    blocks.set(name, [...others, entry].slice(-perBlock));
  };
  return {
    get: (name, atMs) => {
      const found = blocks.get(name)?.find((entry) => entry.fromMs <= atMs && atMs <= entry.toMs);
      if (found === undefined) return null;
      remember(name, found);
      return found.result;
    },
    put: (name, atMs, result) => {
      const entry = entryOf(atMs, result, atMs + SETTLED_MS <= nowMs());
      if (entry !== null) remember(name, entry);
    },
    clear: () => {
      blocks.clear();
    },
  };
}

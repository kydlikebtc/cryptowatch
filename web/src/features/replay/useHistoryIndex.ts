import { useEffect, useState } from "react";

import { fetchHistoryIndex } from "../../data/history.ts";
import type { HistoryIndex } from "../../data/history.ts";
import { describeReplayFailure } from "../../data/replayErrors.ts";
import { createLogger } from "../../lib/logger.ts";
import type { TimeBounds } from "./replayGrid.ts";

const log = createLogger("replay.index");

const RETRY_MS = 5_000;
/**
 * 多久重读一次：允许回看的下限一直在往后推，页面开久了，当初读到的最左端就取不到了。
 * 要明显短于中继给起点留的余量（10 分钟，见 `relay.archive.api`）。
 */
const REFRESH_MS = 5 * 60_000;

export type FetchIndexFn = () => Promise<HistoryIndex>;

export interface HistoryRange {
  /** 可回看的范围；还没读到或归档为空时为 null。 */
  readonly bounds: TimeBounds | null;
  /** 需要告诉用户的话（读取失败、归档为空）；没有为 null。 */
  readonly notice: string | null;
}

const UNKNOWN: HistoryRange = { bounds: null, notice: null };

function toRange(index: HistoryIndex): HistoryRange {
  if (index.firstMs === null || index.lastMs === null) return { bounds: null, notice: "归档里还没有快照" };
  return { bounds: { minMs: index.firstMs, maxMs: index.lastMs }, notice: null };
}

/**
 * 读可回看的范围，之后定期重读；暂时性失败自动重试，已经有范围时沿用旧的。
 *
 * @param ready 会话确认了没有。接口要登录：带码链接打开时页面先于登录渲染，提前去读只会得到 401。
 */
export function useHistoryIndex(ready: boolean, fetchIndexFn: FetchIndexFn = fetchHistoryIndex): HistoryRange {
  const [range, setRange] = useState(UNKNOWN);
  useEffect(() => {
    if (!ready) return undefined;
    let cancelled = false;
    let timer: ReturnType<typeof setTimeout> | undefined;
    const load = async (): Promise<void> => {
      let nextMs = REFRESH_MS;
      try {
        const index = await fetchIndexFn();
        if (!cancelled) setRange(toRange(index));
      } catch (error) {
        if (cancelled) return;
        const failure = describeReplayFailure(error);
        log.warn("index.failed", { error, retryable: failure.retryable });
        const failed = { bounds: null, notice: `读不到可回看的范围：${failure.text}` };
        setRange((known) => (known.bounds === null ? failed : known));
        if (failure.retryable) nextMs = failure.retryAfterMs ?? RETRY_MS;
      }
      if (!cancelled) timer = setTimeout(() => void load(), nextMs);
    };
    void load();
    return () => {
      cancelled = true;
      clearTimeout(timer);
    };
  }, [fetchIndexFn, ready]);
  return range;
}

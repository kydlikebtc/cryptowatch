import type { SqueezeBlock } from "../../contract/index.ts";
import type { BlockStore } from "../../data/blockStore.ts";
import { createLogger } from "../../lib/logger.ts";
import { SQUEEZE_ALERTS_CONFIG } from "./config.ts";
import { trackEntries } from "./stageEntries.ts";
import type { EntryTrack, StageEntry } from "./stageEntries.ts";

const log = createLogger("squeezeAlerts.watch");

export interface SqueezeWatchDeps {
  readonly blockStore: BlockStore;
  readonly nowMs: () => number;
  /** 一份新数据里有新变化时调用一次；要不要提醒由调用方按设置挑。 */
  readonly onFresh: (fresh: readonly StageEntry[], block: SqueezeBlock) => void;
}

/**
 * 盯住妖币块：第一份对账过的数据只建基线，之后每份数据里新出现的「进入某阶段」回调一次。返回停止函数。
 *
 * 和「正在对账」（status 为 loading）的关系分两种：
 * - 刚开始盯时，手上可能是离开前留下的旧数据，同步随后才标成对账中：拿旧数据建的基线作废，
 *   等对账后的第一份重建，否则人不在时产生的变化会全被当成刚发生的。对账失败时手上仍是旧数据，继续等；
 * - 盯了一阵之后再对账（断线重连、从休眠里醒来）：基线留着，恢复后把错过的补上。
 */
export function watchSqueeze({ blockStore, nowMs, onFresh }: SqueezeWatchDeps): () => void {
  let track: EntryTrack | null = null;
  let last: SqueezeBlock | null = null;
  // 开始盯与开始同步几乎同时发生：过了这一小会儿，再遇到的对账就是后一种了。
  let starting = true;
  const started = setTimeout(() => {
    starting = false;
  }, SQUEEZE_ALERTS_CONFIG.startingMs);

  const advance = (block: SqueezeBlock): void => {
    const first = track === null;
    const step = trackEntries(track, block, SQUEEZE_ALERTS_CONFIG);
    track = step.track;
    const run = block.run.id;
    if (first) {
      log.info("squeeze.baseline", { run, seen: step.track.seen.size });
      return;
    }
    if (step.regressed) log.warn("squeeze.regressed", { run, runMs: block.run.started_ms });
    const oldest = nowMs() - SQUEEZE_ALERTS_CONFIG.lateMaxMs;
    const fresh = step.fresh.filter((entry) => entry.enteredMs >= oldest);
    if (step.fresh.length > 0) {
      log.info("squeeze.fresh", { run, count: fresh.length, late: step.fresh.length - fresh.length, ids: fresh.map((e) => e.id) });
    }
    if (fresh.length > 0) onFresh(fresh, block);
  };

  const onBlocks = (): void => {
    const { status, envelope, error } = blockStore.getState().squeeze;
    if (envelope === null) return;
    if (status === "loading" && starting && track !== null) {
      log.debug("squeeze.baseline_reset", { run: envelope.payload.run.id });
      track = null;
      last = null;
    }
    if (status !== "ready" || error !== null || envelope.payload === last) return;
    last = envelope.payload;
    advance(envelope.payload);
  };
  onBlocks();
  const unsubscribe = blockStore.subscribe(onBlocks);
  return () => {
    clearTimeout(started);
    unsubscribe();
  };
}

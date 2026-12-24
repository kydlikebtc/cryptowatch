import type { SqueezeCandidate } from "../../contract/index.ts";

const MINUTE_MS = 60_000;
const HOUR_MIN = 60;
const DAY_H = 24;
/** 不满两天按小时写：「已 30 小时」比「已 1 天」准。 */
const HOURS_UNTIL_H = 2 * DAY_H;

/** 停留时长。先取整到分钟：行情时刻比进入时刻早几秒取，直接去尾会把 27 小时写成 26 小时。 */
export function fmtStay(ms: number): string {
  const minutes = Math.round(ms / MINUTE_MS);
  if (minutes < 1) return "刚进入";
  if (minutes < HOUR_MIN) return `已 ${minutes} 分钟`;
  const hours = Math.floor(minutes / HOUR_MIN);
  return hours < HOURS_UNTIL_H ? `已 ${hours} 小时` : `已 ${Math.floor(hours / DAY_H)} 天`;
}

/**
 * 候选在当前阶段停留了多久；旧快照或没有记录时为 null。
 * 只算到最后一次看到它的时刻：扫描停更以后它是否还在这个阶段没人知道，不能按现在的时间越算越长。
 */
export function stageStay(candidate: Pick<SqueezeCandidate, "stage_entered_ms" | "updated_ms">): string | null {
  const { stage_entered_ms: enteredMs, updated_ms: seenMs } = candidate;
  return enteredMs === null ? null : fmtStay(seenMs - enteredMs);
}

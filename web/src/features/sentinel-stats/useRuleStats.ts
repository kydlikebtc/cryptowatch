import { useBlock } from "../../app/hooks.ts";
import { APP_CONFIG } from "../../config.ts";
import type { SentinelStatsBlock } from "../../contract/index.ts";
import { confirmedMsOf } from "../../data/blockStore.ts";
import { ageLevel } from "../health/health.ts";
import type { AgeLevel } from "../health/health.ts";
import { statsFor } from "./statsModel.ts";
import type { RuleStats, StatsKey } from "./statsModel.ts";

export interface RuleStatsView {
  readonly block: SentinelStatsBlock;
  readonly stats: RuleStats;
  readonly generatedMs: number;
  /** 数据年龄等级；刚回到页面、旧数据还在对账时为 null（变旧是因为页面之前没在拉）。 */
  readonly level: AgeLevel | null;
}

/**
 * 取一个哨兵事件对应的历史统计。取不到返回 null：块还没有数据、事件来自没有事后统计的服务、
 * 事件是旧规则版本产生的。只读已经在同步的块，自己不触发拉取。
 *
 * @param nowMs 由列表统一给出，避免每条事件各开一个定时器。
 */
export function useRuleStats(event: StatsKey, nowMs: number): RuleStatsView | null {
  const state = useBlock("sentinel_stats");
  const { envelope, status } = state;
  const confirmedMs = confirmedMsOf(state);
  if (envelope === null || confirmedMs === null) return null;
  const stats = statsFor(envelope.payload, event);
  if (stats === null) return null;
  const level =
    status === "loading" ? null : ageLevel(confirmedMs, envelope.cadence_s, nowMs, APP_CONFIG.health);
  return { block: envelope.payload, stats, generatedMs: envelope.generated_ms, level };
}

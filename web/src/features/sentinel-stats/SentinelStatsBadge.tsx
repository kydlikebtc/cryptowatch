import "./sentinelStats.css";

import { useSentinelStatsHost } from "./statsHostContext.ts";
import { ageText, badgeView } from "./statsModel.ts";
import type { StatsKey } from "./statsModel.ts";
import { useRuleStats } from "./useRuleStats.ts";

export interface SentinelStatsBadgeProps {
  readonly event: StatsKey;
  readonly nowMs: number;
}

/**
 * 规则旁的历史统计徽标：点开是「哨兵体检」抽屉（由外层的 SentinelStatsHost 画）。
 * 没有对应的统计时什么都不渲染——没有统计和样本不足是两回事，不能写成「样本不足」。
 */
export function SentinelStatsBadge({ event, nowMs }: SentinelStatsBadgeProps) {
  const view = useRuleStats(event, nowMs);
  const host = useSentinelStatsHost();
  if (view === null) return null;
  const { text, tag } = badgeView(view.stats);
  const age = ageText(view.level);
  return (
    <button
      type="button"
      className={`sbadge sbadge--${tag ?? "none"}`}
      aria-haspopup="dialog"
      title="这条规则过去触发之后的历史统计，点开看完整表"
      onClick={(click) => {
        host.open(event, click.currentTarget);
      }}
    >
      {text}
      {age === null ? null : <span className="sbadge__age"> · {age}</span>}
    </button>
  );
}

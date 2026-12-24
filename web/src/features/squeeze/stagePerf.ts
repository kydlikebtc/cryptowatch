import type { SqueezeBlock, StageCode, StageMeta, StagePerf, WindowStats } from "../../contract/index.ts";
import { fmtInterval, fmtShare } from "../sentinel-stats/statsModel.ts";

/**
 * 阶段事后表现的展示逻辑。纪律同哨兵体检：样本不足只写次数，绝不写 0；
 * 胜率必须带次数与区间；不同规则版本不合并。
 */

/** 观察阶段从不记信号，不在表里占一行。 */
const SILENT_STAGE: StageCode = "WATCH";

/** 快照有没有分窗口的表现。规则写了统计周期就算有：还没有信号时数据是空的，但口径已经是新的。 */
export function hasPerf(block: SqueezeBlock): boolean {
  return block.rules.signals.perf_periods_d.length > 0 || block.stage_perf.length > 0;
}

/** 有没有任何可以给人看的记录。 */
export function hasSignalRecords(block: SqueezeBlock): boolean {
  return block.signals.length > 0 || block.stage_perf.length > 0 || block.stage_stats.some((row) => row.count > 0);
}

function ascending(values: Iterable<number>): readonly number[] {
  return [...new Set(values)].sort((a, b) => a - b);
}

/** 可选的统计周期（天），升序；数据里多出来的也列上，不丢行。 */
export function perfPeriods(block: SqueezeBlock): readonly number[] {
  return ascending([...block.rules.signals.perf_periods_d, ...block.stage_perf.map((row) => row.period_d)]);
}

/** 表头的窗口（小时），升序。 */
export function perfWindows(block: SqueezeBlock): readonly number[] {
  const present = block.stage_perf.flatMap((row) => row.by_window.map((cell) => cell.window_h));
  return ascending([...block.rules.signals.windows_h, ...present]);
}

export interface PerfRow {
  readonly stage: StageMeta;
  /** 这个周期里没有信号时为 null。 */
  readonly perf: StagePerf | null;
}

/** 某个周期的全部行：每个会记信号的阶段至少一行，切换周期时行不会跳。 */
export function perfRows(block: SqueezeBlock, periodD: number): readonly PerfRow[] {
  return block.rules.stages
    .filter((stage) => stage.code !== SILENT_STAGE)
    .flatMap((stage): readonly PerfRow[] => {
      const mine = block.stage_perf.filter((row) => row.stage_code === stage.code && row.period_d === periodD);
      return mine.length === 0 ? [{ stage, perf: null }] : mine.map((perf) => ({ stage, perf }));
    });
}

export type PerfCell =
  | { readonly kind: "insufficient"; readonly filled: number }
  | {
      readonly kind: "stats";
      readonly avgRet: number | null;
      readonly medRet: number | null;
      /** 胜率与 95% 区间："57%（49–65）"。 */
      readonly winText: string;
      readonly mfe: number | null;
      readonly mae: number | null;
      readonly countText: string;
      readonly title: string;
    };

export function perfCell(stats: WindowStats): PerfCell {
  if (stats.sample_tag === "insufficient") return { kind: "insufficient", filled: stats.filled };
  const count = `${stats.filled} 次`;
  return {
    kind: "stats",
    avgRet: stats.avg_ret_pct,
    medRet: stats.med_ret_pct,
    winText: `${fmtShare(stats.win_rate_pct)}（${fmtInterval(stats.ci_low_pct, stats.ci_high_pct)}）`,
    mfe: stats.avg_mfe_pct,
    mae: stats.avg_mae_pct,
    countText: stats.sample_tag === "low_confidence" ? `${count} · 低置信` : count,
    title:
      stats.n_eff === null ? `已回填 ${count}` : `已回填 ${count}，其中互不重叠 ${stats.n_eff} 次`,
  };
}

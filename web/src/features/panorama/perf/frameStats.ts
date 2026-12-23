import { quantile } from "../geometry/scale.ts";

export interface FrameStats {
  readonly count: number;
  readonly p50: number;
  readonly p95: number;
  readonly max: number;
  /** 超过 limitMs 的帧数。 */
  readonly over: number;
}

/** 相邻时间戳之差，即每一帧的耗时。 */
export function frameDurations(stamps: readonly number[]): readonly number[] {
  return stamps.slice(1).map((stamp, index) => stamp - (stamps[index] ?? stamp));
}

export function frameStats(durations: readonly number[], limitMs: number): FrameStats {
  if (durations.length === 0) throw new Error("没有采到任何一帧，无法统计");
  return {
    count: durations.length,
    p50: quantile(durations, 0.5) ?? 0,
    p95: quantile(durations, 0.95) ?? 0,
    max: durations.reduce((top, value) => Math.max(top, value), 0),
    over: durations.filter((value) => value > limitMs).length,
  };
}

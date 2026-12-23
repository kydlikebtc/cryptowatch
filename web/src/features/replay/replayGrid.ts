const MINUTE_MS = 60_000;

/** 「一格」可选多长。归档 7 天内约每分钟一份，7–30 天每 5 分钟一份，更早每小时一份。 */
export const STEPS = [
  { ms: MINUTE_MS, label: "1 分钟" },
  { ms: 5 * MINUTE_MS, label: "5 分钟" },
  { ms: 60 * MINUTE_MS, label: "1 小时" },
] as const;

export const DEFAULT_STEP_MS: number = STEPS[1].ms;

/** 可回看的时间范围（两端都含）。 */
export interface TimeBounds {
  readonly minMs: number;
  readonly maxMs: number;
}

function clamp(ms: number, bounds: TimeBounds | null): number {
  return bounds === null ? ms : Math.min(bounds.maxMs, Math.max(bounds.minMs, ms));
}

/**
 * 往前（-1）或往后（1）走一格：落到整格上，不越过可回看范围。
 * 已经到头、没有地方可走时返回 null。
 */
export function neighbour(
  atMs: number,
  direction: 1 | -1,
  stepMs: number,
  bounds: TimeBounds | null,
): number | null {
  const grid =
    direction === 1 ? (Math.floor(atMs / stepMs) + 1) * stepMs : (Math.ceil(atMs / stepMs) - 1) * stepMs;
  const target = clamp(grid, bounds);
  return direction === 1 ? (target > atMs ? target : null) : target < atMs ? target : null;
}

/** 滑块两端：起点向上取整到格上。范围未知或不足一格时为 null（没有滑块可用）。 */
export function sliderRange(bounds: TimeBounds | null, stepMs: number): TimeBounds | null {
  if (bounds === null) return null;
  const minMs = Math.ceil(bounds.minMs / stepMs) * stepMs;
  return minMs < bounds.maxMs ? { minMs, maxMs: bounds.maxMs } : null;
}
